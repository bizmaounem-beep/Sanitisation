"""
waha_service.py
---------------
Lightweight, zero-dependency HTTP client for self-hosted WAHA (WhatsApp HTTP API).
Supports customizable message templates, local phone normalization via default
country code, non-blocking background dispatch, and delivery logging.
"""
import base64
import json
import os
import re
import threading
import logging
import urllib.request
import urllib.error
import urllib.parse

logger = logging.getLogger(__name__)

SESSION_NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


def validate_waha_url(url: str) -> tuple[bool, str]:
    """Validate that WAHA URL uses http:// or https:// with a valid hostname."""
    if not url or not isinstance(url, str):
        return False, 'WAHA URL is required'
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return False, 'WAHA URL must start with http:// or https:// and include a valid host'
    return True, cleaned.rstrip('/')


def validate_waha_session(session: str) -> tuple[bool, str]:
    """Validate that WAHA session matches ^[A-Za-z0-9_-]{1,64}$."""
    if not session or not isinstance(session, str):
        return False, 'WAHA session name is required'
    cleaned = session.strip()
    if not SESSION_NAME_RE.match(cleaned):
        return False, 'WAHA session name must be 1-64 characters (letters, digits, _ or -)'
    return True, cleaned

DEFAULT_WAHA_SETTINGS = {
    'waha_enabled': '0',
    'waha_url': os.environ.get('WAHA_URL', 'http://localhost:3000'),
    'waha_api_key': os.environ.get('WAHA_API_KEY', ''),
    'waha_session': os.environ.get('WAHA_SESSION', 'default'),
    'waha_default_country_code': os.environ.get('WAHA_COUNTRY_CODE', '212'),
    'waha_notify_assigned': '1',
    'waha_notify_submitted': '1',
    'waha_notify_validated': '1',
    'waha_notify_low_stock': '1',
    'waha_worker_lang': 'auto',
    'waha_send_images': '1',
    'waha_group_id': '',
    'waha_group_lang': 'en',
    'waha_group_assigned': '0',
    'waha_group_submitted': '0',
    'waha_group_validated': '0',
    'waha_group_low_stock': '0',
    'waha_tpl_assigned': '',
    'waha_tpl_submitted': '',
    'waha_tpl_validated_approved': '',
    'waha_tpl_validated_rejected': '',
    'waha_tpl_low_stock': '',
}


class _SafeDict(dict):
    def __missing__(self, key):
        return '{' + key + '}'


def render_template(template: str, values: dict) -> str:
    """Safely substitute {placeholders} without raising on unknown keys."""
    try:
        return template.format_map(_SafeDict(values))
    except Exception:
        return template


def format_chat_id(phone: str, default_country_code: str = '') -> str:
    """Convert a phone number or group JID into a WAHA chatId."""
    if not phone:
        return ''
    cleaned = phone.strip()
    if cleaned.endswith('@c.us') or cleaned.endswith('@g.us'):
        return cleaned
    digits = re.sub(r'\D', '', cleaned)
    if digits.startswith('00'):
        digits = digits[2:]
    elif digits.startswith('0') and default_country_code:
        cc = re.sub(r'\D', '', str(default_country_code))
        if cc:
            digits = cc + digits[1:]
    if not digits:
        return ''
    return f'{digits}@c.us'


def load_waha_settings(db) -> dict:
    """Read WAHA configuration from app_settings with sensible defaults."""
    settings = dict(DEFAULT_WAHA_SETTINGS)
    try:
        rows = db.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'waha_%'"
        ).fetchall()
        for r in rows:
            settings[r['key']] = r['value']
    except Exception as e:
        logger.warning('Could not read WAHA settings: %s', e)
    return settings


def save_waha_settings(db, updates: dict) -> dict:
    """Persist WAHA configuration keys to app_settings."""
    allowed_keys = set(DEFAULT_WAHA_SETTINGS.keys())
    for key, val in updates.items():
        if key not in allowed_keys:
            continue
        if key == 'waha_api_key' and val is None:
            continue
        str_val = '1' if val is True else ('0' if val is False else str(val).strip())
        db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str_val),
        )
    db.commit()
    return load_waha_settings(db)


def _waha_request(url: str, method: str = 'GET', api_key: str = '', payload: dict = None, timeout: int = 5):
    ok_url, _ = validate_waha_url(url)
    if not ok_url:
        raise ValueError('Invalid WAHA URL scheme or host')
    headers = {'Accept': 'application/json'}
    if api_key:
        headers['X-Api-Key'] = api_key
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8', errors='replace')
        try:
            return resp.status, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return resp.status, {'raw': raw}


def check_waha_status(settings: dict) -> dict:
    """Check WAHA session connectivity and status."""
    base_url = (settings.get('waha_url') or '').rstrip('/')
    session = settings.get('waha_session') or 'default'
    api_key = settings.get('waha_api_key') or ''
    if not base_url:
        return {'connected': False, 'status': 'NOT_CONFIGURED', 'message': 'WAHA URL is not configured'}

    try:
        code, body = _waha_request(
            f'{base_url}/api/sessions/{session}',
            method='GET',
            api_key=api_key,
            timeout=5,
        )
        status_str = body.get('status', 'UNKNOWN') if isinstance(body, dict) else 'UNKNOWN'
        return {
            'connected': 200 <= code < 300,
            'status': status_str,
            'message': f'WAHA session "{session}" status: {status_str}',
        }
    except urllib.error.HTTPError as e:
        return {'connected': False, 'status': f'HTTP_{e.code}', 'message': f'WAHA returned HTTP {e.code}'}
    except Exception as e:
        return {'connected': False, 'status': 'OFFLINE', 'message': f'Cannot reach WAHA at {base_url}: {e}'}


def start_waha_session(settings: dict) -> dict:
    """Create and/or start the configured WAHA session (compatible with WAHA Core & latest)."""
    base_url = (settings.get('waha_url') or '').rstrip('/')
    session = settings.get('waha_session') or 'default'
    api_key = settings.get('waha_api_key') or ''
    if not base_url:
        return {'ok': False, 'message': 'WAHA URL is not configured'}

    attempts = [
        (f'{base_url}/api/sessions', {'name': session, 'start': True}),
        (f'{base_url}/api/sessions/{session}/start', None),
        (f'{base_url}/api/sessions/start', {'name': session}),
    ]
    last_err = 'Unable to start session'
    for url, payload in attempts:
        try:
            code, body = _waha_request(url, method='POST', api_key=api_key, payload=payload, timeout=10)
            if 200 <= code < 300:
                status_str = body.get('status', 'STARTING') if isinstance(body, dict) else 'STARTING'
                return {'ok': True, 'status': status_str, 'message': f'Session "{session}" status: {status_str}'}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode('utf-8', errors='replace')[:200]
            if e.code == 422 and 'already' in err_body.lower():
                last_err = err_body
                continue
            if e.code == 404:
                last_err = f'HTTP 404 on {url}'
                continue
            return {'ok': False, 'status': f'HTTP_{e.code}', 'message': f'WAHA HTTP {e.code}: {err_body}'}
        except Exception as e:
            return {'ok': False, 'status': 'OFFLINE', 'message': f'Cannot reach WAHA at {base_url}: {e}'}

    return {'ok': True, 'status': 'STARTING', 'message': f'Session "{session}" is already created ({last_err})'}


def get_waha_qr(settings: dict) -> dict:
    """Fetch the WhatsApp login QR code PNG from WAHA as a base64 data URI."""
    ok_url, base_url = validate_waha_url(settings.get('waha_url') or '')
    ok_sess, session = validate_waha_session(settings.get('waha_session') or 'default')
    api_key = settings.get('waha_api_key') or ''
    if not ok_url:
        return {'ok': False, 'message': base_url}
    if not ok_sess:
        return {'ok': False, 'message': session}

    url = f'{base_url}/api/{session}/auth/qr?format=image'
    headers = {'Accept': 'image/png, application/json'}
    if api_key:
        headers['X-Api-Key'] = api_key
    req = urllib.request.Request(url, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            content_type = resp.headers.get('Content-Type', '')
            raw = resp.read()
            if 'image/' in content_type or raw[:4] == b'\x89PNG':
                b64 = base64.b64encode(raw).decode('ascii')
                return {'ok': True, 'qr_data_url': f'data:image/png;base64,{b64}'}
            data = json.loads(raw.decode('utf-8', errors='replace'))
            if isinstance(data, dict) and data.get('data'):
                mime = data.get('mimetype', 'image/png')
                return {'ok': True, 'qr_data_url': f"data:{mime};base64,{data['data']}"}
            return {'ok': False, 'message': 'QR code not available yet (session may already be connected or still starting)'}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8', errors='replace')[:200]
        return {'ok': False, 'message': f'QR not available (HTTP {e.code}): {err_body}'}
    except Exception as e:
        return {'ok': False, 'message': f'Cannot reach WAHA at {base_url}: {e}'}


def list_waha_groups(settings: dict) -> dict:
    """Fetch WhatsApp groups from WAHA so the coordinator can pick a target group."""
    base_url = (settings.get('waha_url') or '').rstrip('/')
    session = settings.get('waha_session') or 'default'
    api_key = settings.get('waha_api_key') or ''
    if not base_url:
        return {'ok': False, 'groups': [], 'message': 'WAHA URL is not configured'}

    def _extract_groups(data) -> list[dict]:
        items = data if isinstance(data, list) else (data.get('groups') or data.get('chats') or [] if isinstance(data, dict) else [])
        groups = []
        seen = set()
        for g in items:
            if not isinstance(g, dict):
                continue
            raw_id = g.get('id') or g.get('JID') or g.get('jid') or ''
            if isinstance(raw_id, dict):
                raw_id = raw_id.get('_serialized') or raw_id.get('user') or ''
            gid = str(raw_id).strip()
            if not gid or '@g.us' not in gid or gid in seen:
                continue
            seen.add(gid)
            name = (g.get('subject') or g.get('name') or g.get('Name') or gid).strip()
            groups.append({'id': gid, 'name': name})
        groups.sort(key=lambda x: x['name'].lower())
        return groups

    last_err = ''
    for path in (f'{base_url}/api/{session}/groups', f'{base_url}/api/{session}/chats'):
        try:
            code, data = _waha_request(path, method='GET', api_key=api_key, timeout=10)
            if 200 <= code < 300:
                groups = _extract_groups(data)
                return {
                    'ok': True,
                    'groups': groups,
                    'message': f'Loaded {len(groups)} WhatsApp group(s)' if groups else 'No WhatsApp groups found on this account',
                }
        except urllib.error.HTTPError as e:
            err_body = e.read().decode('utf-8', errors='replace')[:200]
            last_err = f'WAHA HTTP {e.code}: {err_body}'
            if e.code in (401, 403):
                return {'ok': False, 'groups': [], 'message': last_err}
        except Exception as e:
            last_err = f'Cannot reach WAHA at {base_url}: {e}'
            return {'ok': False, 'groups': [], 'message': last_err}

    return {'ok': False, 'groups': [], 'message': last_err or 'Could not load WhatsApp groups'}


def send_whatsapp_text(settings: dict, phone: str, text: str) -> tuple[bool, str]:
    """Send a single WhatsApp text message via WAHA synchronously."""
    base_url = (settings.get('waha_url') or '').rstrip('/')
    session = settings.get('waha_session') or 'default'
    api_key = settings.get('waha_api_key') or ''
    default_cc = settings.get('waha_default_country_code') or ''
    chat_id = format_chat_id(phone, default_cc)

    if not base_url:
        return False, 'WAHA URL is not configured'
    if not chat_id:
        return False, f'Invalid or empty recipient phone number ({phone!r})'

    payload = {
        'session': session,
        'chatId': chat_id,
        'text': text,
    }
    try:
        code, _ = _waha_request(
            f'{base_url}/api/sendText',
            method='POST',
            api_key=api_key,
            payload=payload,
            timeout=8,
        )
        if 200 <= code < 300:
            logger.info('WAHA message sent to %s', chat_id)
            return True, f'Sent to {chat_id}'
        return False, f'WAHA returned HTTP {code} for {chat_id}'
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8', errors='replace')[:200]
        logger.warning('WAHA HTTP error %s sending to %s: %s', e.code, chat_id, err_body)
        return False, f'WAHA HTTP {e.code} ({chat_id}): {err_body}'
    except Exception as e:
        logger.warning('WAHA delivery failed for %s: %s', chat_id, e)
        return False, f'Failed ({chat_id}): {e}'


def send_whatsapp_image(settings: dict, phone: str, image_rel_path: str, caption: str) -> tuple[bool, str]:
    """Send a WhatsApp image with caption via WAHA /api/sendImage, falling back to text if unavailable."""
    base_url = (settings.get('waha_url') or '').rstrip('/')
    session = settings.get('waha_session') or 'default'
    api_key = settings.get('waha_api_key') or ''
    default_cc = settings.get('waha_default_country_code') or ''
    chat_id = format_chat_id(phone, default_cc)

    if not base_url:
        return False, 'WAHA URL is not configured'
    if not chat_id:
        return False, f'Invalid or empty recipient phone number ({phone!r})'

    uploads_root = os.path.realpath(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'uploads')
    )
    rel_clean = (image_rel_path or '').lstrip('/\\')
    full_path = os.path.realpath(os.path.join(uploads_root, rel_clean))
    if not rel_clean or not full_path.startswith(uploads_root + os.sep) or not os.path.isfile(full_path):
        return send_whatsapp_text(settings, phone, caption)

    ext = os.path.splitext(full_path)[1].lower()
    mime_map = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif'}
    mime = mime_map.get(ext, 'image/jpeg')

    try:
        with open(full_path, 'rb') as f:
            b64_data = base64.b64encode(f.read()).decode('ascii')
    except Exception as e:
        logger.warning('Could not read upload %s for WAHA image: %s', full_path, e)
        return send_whatsapp_text(settings, phone, caption)

    payload = {
        'session': session,
        'chatId': chat_id,
        'caption': caption,
        'file': {
            'mimetype': mime,
            'filename': os.path.basename(full_path),
            'data': b64_data,
        },
    }
    try:
        code, _ = _waha_request(
            f'{base_url}/api/sendImage',
            method='POST',
            api_key=api_key,
            payload=payload,
            timeout=15,
        )
        if 200 <= code < 300:
            logger.info('WAHA image message sent to %s', chat_id)
            return True, f'Sent image to {chat_id}'
        logger.warning('WAHA sendImage returned HTTP %s; falling back to text', code)
        return send_whatsapp_text(settings, phone, caption)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8', errors='replace')[:200]
        logger.warning('WAHA sendImage HTTP %s (%s): %s — falling back to text', e.code, chat_id, err_body)
        if e.code in (401, 403):
            return False, f'WAHA HTTP {e.code} ({chat_id}): {err_body}'
        return send_whatsapp_text(settings, phone, caption)
    except Exception as e:
        logger.warning('WAHA sendImage failed for %s: %s — falling back to text', chat_id, e)
        return send_whatsapp_text(settings, phone, caption)


def dispatch_whatsapp_messages(settings: dict, recipients_with_messages: list, on_result=None):
    """Send one or more (phone, text[, image_rel_path]) messages in a background daemon thread."""
    if settings.get('waha_enabled') != '1':
        return
    valid = []
    for item in recipients_with_messages:
        if not item or len(item) < 2:
            continue
        phone, text = item[0], item[1]
        img_rel = item[2] if len(item) >= 3 else None
        if phone and text:
            valid.append((phone, text, img_rel))
    if not valid:
        return

    snapshot = dict(settings)
    send_images = snapshot.get('waha_send_images', '1') == '1'

    def _worker():
        for phone, text, img_rel in valid:
            if send_images and img_rel:
                ok, detail = send_whatsapp_image(snapshot, phone, img_rel, text)
            else:
                ok, detail = send_whatsapp_text(snapshot, phone, text)
            if on_result:
                try:
                    on_result(phone, ok, detail)
                except Exception:
                    pass

    threading.Thread(target=_worker, daemon=True).start()


# --- Customizable + Trilingual Message Builders (EN / FR / AR) ---

def build_task_assigned_msg(
    lang: str,
    task_id: int,
    protocol_name: str,
    node_name: str,
    supervisor_name: str,
    worker_name: str = '',
    custom_template: str = '',
) -> str:
    if custom_template and custom_template.strip():
        return render_template(custom_template.strip(), {
            'task_id': task_id,
            'protocol': protocol_name,
            'machine': node_name,
            'worker': worker_name,
            'supervisor': supervisor_name,
        })
    if lang == 'fr':
        worker_line = f"\nAssigné à : {worker_name}" if worker_name else ""
        return (
            f"Nouvelle tâche d'assainissement #{task_id}\n"
            f"Protocole : {protocol_name}\n"
            f"Zone / Machine : {node_name}"
            f"{worker_line}\n"
            f"Superviseur : {supervisor_name}"
        )
    if lang == 'ar':
        worker_line = f"\nالمكلّف: {worker_name}" if worker_name else ""
        return (
            f"مهمة تعقيم جديدة #{task_id}\n"
            f"البروتوكول: {protocol_name}\n"
            f"المنطقة / الآلة: {node_name}"
            f"{worker_line}\n"
            f"المشرف: {supervisor_name}"
        )
    worker_line = f"\nAssigned to: {worker_name}" if worker_name else ""
    return (
        f"New Sanitation Task #{task_id}\n"
        f"Protocol: {protocol_name}\n"
        f"Area / Machine: {node_name}"
        f"{worker_line}\n"
        f"Supervisor: {supervisor_name}"
    )


def build_task_submitted_msg(
    lang: str,
    task_id: int,
    protocol_name: str,
    node_name: str,
    worker_name: str,
    supervisor_name: str = '',
    custom_template: str = '',
) -> str:
    if custom_template and custom_template.strip():
        return render_template(custom_template.strip(), {
            'task_id': task_id,
            'protocol': protocol_name,
            'machine': node_name,
            'worker': worker_name,
            'supervisor': supervisor_name,
        })
    if lang == 'fr':
        return (
            f"Tâche #{task_id} en attente de validation\n"
            f"Protocole : {protocol_name}\n"
            f"Zone / Machine : {node_name}\n"
            f"Agent : {worker_name}"
        )
    if lang == 'ar':
        return (
            f"المهمة #{task_id} بانتظار التحقق والاعتماد\n"
            f"البروتوكول: {protocol_name}\n"
            f"المنطقة / الآلة: {node_name}\n"
            f"العامل: {worker_name}"
        )
    return (
        f"Task #{task_id} Ready for Validation\n"
        f"Protocol: {protocol_name}\n"
        f"Area / Machine: {node_name}\n"
        f"Worker: {worker_name}"
    )


def build_task_validated_msg(
    lang: str,
    task_id: int,
    protocol_name: str,
    node_name: str,
    approved: bool,
    reason: str = '',
    worker_name: str = '',
    custom_approved_template: str = '',
    custom_rejected_template: str = '',
) -> str:
    tpl = custom_approved_template if approved else custom_rejected_template
    if tpl and tpl.strip():
        return render_template(tpl.strip(), {
            'task_id': task_id,
            'protocol': protocol_name,
            'machine': node_name,
            'worker': worker_name,
            'reason': reason,
        })
    if approved:
        if lang == 'fr':
            return f"Tâche #{task_id} approuvée\nProtocole : {protocol_name}\nZone / Machine : {node_name}"
        if lang == 'ar':
            return f"تم اعتماد المهمة #{task_id}\nالبروتوكول: {protocol_name}\nالمنطقة / الآلة: {node_name}"
        return f"Task #{task_id} Approved\nProtocol: {protocol_name}\nArea / Machine: {node_name}"
    else:
        if lang == 'fr':
            return f"Tâche #{task_id} rejetée\nProtocole : {protocol_name}\nZone / Machine : {node_name}\nMotif : {reason}"
        if lang == 'ar':
            return f"تم رفض المهمة #{task_id}\nالبروتوكول: {protocol_name}\nالمنطقة / الآلة: {node_name}\nالسبب: {reason}"
        return f"Task #{task_id} Rejected\nProtocol: {protocol_name}\nArea / Machine: {node_name}\nReason: {reason}"


def build_low_stock_msg(
    lang: str,
    item_name: str,
    stock: float,
    min_stock: float,
    unit: str,
    custom_template: str = '',
) -> str:
    if custom_template and custom_template.strip():
        return render_template(custom_template.strip(), {
            'item': item_name,
            'stock': stock,
            'min_stock': min_stock,
            'unit': unit,
        })
    if lang == 'fr':
        return (
            f"Alerte stock bas : {item_name}\n"
            f"Stock actuel : {stock} {unit} (seuil : {min_stock} {unit})"
        )
    if lang == 'ar':
        return (
            f"تنبيه نقص المخزون: {item_name}\n"
            f"المخزون الحالي: {stock} {unit} (الحد الأدنى: {min_stock} {unit})"
        )
    return (
        f"Low Stock Alert: {item_name}\n"
        f"Current stock: {stock} {unit} (threshold: {min_stock} {unit})"
    )
