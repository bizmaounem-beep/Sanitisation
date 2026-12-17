"""
email_service.py
----------------
Zero-dependency, TLS-enforced SMTP client for Coordinator password recovery
(designed for Gmail App Passwords via smtp.gmail.com:465 over SSL/TLS).
"""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

logger = logging.getLogger(__name__)

DEFAULT_EMAIL_SETTINGS = {
    'smtp_enabled': '0',
    'smtp_host': os.environ.get('SMTP_HOST', 'smtp.gmail.com'),
    'smtp_port': os.environ.get('SMTP_PORT', '465'),
    'smtp_email': os.environ.get('SMTP_EMAIL', ''),
    'smtp_password': os.environ.get('SMTP_PASSWORD', ''),
}


def load_email_settings(db) -> dict:
    """Load SMTP settings from app_settings with safe defaults."""
    settings = dict(DEFAULT_EMAIL_SETTINGS)
    try:
        rows = db.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'smtp_%'"
        ).fetchall()
        for r in rows:
            settings[r['key']] = r['value']
    except Exception as e:
        logger.warning('Could not read SMTP settings: %s', e)
    return settings


def save_email_settings(db, updates: dict) -> dict:
    """Persist allowed SMTP settings to app_settings."""
    allowed = set(DEFAULT_EMAIL_SETTINGS.keys())
    for k, v in updates.items():
        if k not in allowed:
            continue
        if isinstance(v, bool):
            val = '1' if v else '0'
        else:
            val = '' if v is None else str(v).strip()
        db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (k, val),
        )
    return load_email_settings(db)


def send_email_tls(settings: dict, to_email: str, subject: str, body: str) -> tuple[bool, str]:
    """Send an email over TLS (SSL port 465 or STARTTLS port 587)."""
    host = (settings.get('smtp_host') or 'smtp.gmail.com').strip()
    try:
        port = int(settings.get('smtp_port') or 465)
    except (TypeError, ValueError):
        port = 465
    sender = (settings.get('smtp_email') or '').strip()
    password = (settings.get('smtp_password') or '').strip()

    if not sender or not password:
        return False, 'Gmail SMTP email and App Password are not configured'
    if not to_email or not isinstance(to_email, str) or '@' not in to_email:
        return False, 'Invalid recipient email address'
    if not (1 <= port <= 65535):
        return False, 'Invalid SMTP port'
    clean_to = to_email.strip()
    clean_subject = str(subject or '').replace('\r', ' ').replace('\n', ' ').strip()
    if '\r' in clean_to or '\n' in clean_to or '\r' in sender or '\n' in sender:
        return False, 'Invalid characters in email address'

    msg = EmailMessage()
    msg['Subject'] = clean_subject
    msg['From'] = sender
    msg['To'] = clean_to
    msg.set_content(body)

    context = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=12, context=context) as server:
                server.login(sender, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=12) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(sender, password)
                server.send_message(msg)
        logger.info('Recovery email sent to %s via %s:%s', to_email, host, port)
        return True, f'Email sent to {to_email}'
    except smtplib.SMTPAuthenticationError:
        logger.warning('SMTP authentication failed for %s', sender)
        return False, 'Gmail authentication failed. Use a 16-character Google App Password (not your regular Gmail password).'
    except Exception as e:
        logger.warning('SMTP send failed: %s', e)
        return False, f'SMTP error: {e}'


def build_recovery_otp_email(lang: str, username: str, code: str, expires_minutes: int = 10) -> tuple[str, str]:
    """Return (subject, body) for Coordinator 6-digit password recovery code."""
    if lang == 'fr':
        subject = 'Code de récupération — Système de Gestion d\'Assainissement'
        body = (
            f"Bonjour {username},\n\n"
            f"Votre code de récupération à usage unique est : {code}\n\n"
            f"Ce code expire dans {expires_minutes} minutes et sera verrouillé après 5 tentatives incorrectes.\n"
            f"Si vous n'avez pas demandé cette réinitialisation, ignorez cet e-mail."
        )
        return subject, body
    if lang == 'ar':
        subject = 'رمز استعادة كلمة المرور — نظام إدارة التعقيم والنظافة'
        body = (
            f"مرحباً {username}،\n\n"
            f"رمز التحقق لمرة واحدة لاستعادة كلمة المرور هو: {code}\n\n"
            f"ينتهي هذا الرمز خلال {expires_minutes} دقائق ويُلغى تلقائياً بعد 5 محاولات خاطئة.\n"
            f"إذا لم تطلب إعادة تعيين كلمة المرور، يرجى تجاهل هذه الرسالة."
        )
        return subject, body
    subject = 'Password Recovery Code — Sanitation Operations'
    body = (
        f"Hello {username},\n\n"
        f"Your one-time password recovery code is: {code}\n\n"
        f"This code expires in {expires_minutes} minutes and locks after 5 failed attempts.\n"
        f"If you did not request a password reset, you can safely ignore this email."
    )
    return subject, body


def build_recovery_otp_whatsapp(lang: str, username: str, code: str, expires_minutes: int = 10) -> str:
    """Return WhatsApp message text for Coordinator 6-digit password recovery code."""
    if lang == 'fr':
        return (
            f"Code de récupération ({username}) : {code}\n"
            f"Valide {expires_minutes} min (usage unique). Ne partagez jamais ce code."
        )
    if lang == 'ar':
        return (
            f"رمز استعادة كلمة المرور ({username}): {code}\n"
            f"صالح لمدة {expires_minutes} دقائق (لاستخدام واحد فقط). لا تشارك هذا الرمز مع أحد."
        )
    return (
        f"Sanitation Operations Recovery Code ({username}): {code}\n"
        f"Valid for {expires_minutes} minutes (one-time use). Never share this code."
    )
