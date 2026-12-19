import os
import sys
import math
import sqlite3
import json
import datetime
import threading
import time
import logging
from functools import wraps
from flask import Flask, request, jsonify, render_template, send_from_directory, g, has_app_context
from werkzeug.security import generate_password_hash, check_password_hash
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# --- Utility modules ---
from utils.logging_config import configure_logging
from utils.security_utils import generate_secure_token, is_session_expired, make_session, parse_session_row
from utils.image_utils import save_base64_image
from utils.report_service import (
    compute_report_metrics,
    style_excel_table,
    autofit_columns,
    sanitize_excel_row,
    send_workbook,
    HEADER_FILL,
    HEADER_FONT,
    NORMAL_FONT,
    ALERT_FONT,
    THIN_BORDER,
)
from utils.waha_service import (
    load_waha_settings,
    save_waha_settings,
    validate_waha_url,
    validate_waha_session,
    check_waha_status,
    start_waha_session,
    get_waha_qr,
    list_waha_groups,
    send_whatsapp_text,
    dispatch_whatsapp_messages,
    build_task_assigned_msg,
    build_task_submitted_msg,
    build_task_validated_msg,
    build_low_stock_msg,
)
from utils.email_service import (
    load_email_settings,
    save_email_settings,
    send_email_tls,
    build_recovery_otp_email,
    build_recovery_otp_whatsapp,
)

# --- Configure structured logging (must happen before Flask app init) ---
configure_logging()
logger = logging.getLogger(__name__)

app = Flask(__name__)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, 'database.db')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB max request payload

VALID_ROLES = ('coordinator', 'supervisor', 'worker', 'validator')
SELF_REGISTER_ROLES = ('supervisor', 'worker', 'validator')
VALID_TASK_STATUSES = ('assigned', 'accepted', 'in_progress', 'pending_validation', 'completed', 'rejected')
VALID_FACILITY_TYPES = ('facility', 'station', 'area', 'machine', 'line')
VALID_FACILITY_STATUSES = ('active', 'maintenance', 'inactive')
VALID_INVENTORY_CATEGORIES = ('chemical', 'consumable', 'equipment')

# --- Rate Limiter (in-memory, suitable for factory intranet) ---
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],          # No global limit; applied per-route
    storage_uri='memory://',
    on_breach=lambda limit_info: None  # Handled by Flask-Limiter's 429 response
)

# Active user sessions store (token -> session dict)
# In-memory cache; sessions are also persisted in the DB to survive restarts.
ACTIVE_SESSIONS = {}
SESSIONS_LOCK = threading.RLock()


def _get_json_body() -> dict:
    """Safely parse JSON request body as a dict."""
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _clean_str(val) -> str:
    """Return stripped string if val is a str, else empty string."""
    return val.strip() if isinstance(val, str) else ''


def _parse_finite_float(val):
    """Parse a finite float (rejecting bool, None, NaN, Inf); returns None if invalid."""
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _parse_limit(raw, default=500, max_val=2000) -> int:
    """Safely parse a query limit parameter clamped to [1, max_val]."""
    try:
        val = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return max(1, min(val, max_val))


def _get_bearer_token() -> str | None:
    auth_header = request.headers.get('Authorization', '')
    if auth_header and auth_header.startswith('Bearer '):
        tok = auth_header.split(' ', 1)[1].strip()
        return tok or None
    return None

# --- Security Headers ---
@app.after_request
def add_security_headers(response):
    """Inject hardened HTTP security headers on every response."""
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-XSS-Protection'] = '1; mode=block'
    response.headers['Referrer-Policy'] = 'strict-origin'
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://fonts.gstatic.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:;"
    )
    return response

# Ensure static directories exist
os.makedirs('static/uploads', exist_ok=True)
os.makedirs('backups', exist_ok=True)
os.makedirs('logs', exist_ok=True)

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE, timeout=15.0)
        db.row_factory = sqlite3.Row
        # Enable Foreign Keys, WAL mode, and busy timeout for concurrent access
        db.execute("PRAGMA foreign_keys = ON;")
        db.execute("PRAGMA journal_mode = WAL;")
        db.execute("PRAGMA busy_timeout = 15000;")
    return db

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

def init_db():
    """Initializes the database using schema.sql and auto-hashes seed passwords."""
    with app.app_context():
        db = get_db()
        cursor = db.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
        users_table_exists = cursor.fetchone()
        
        if not users_table_exists:
            with app.open_resource('schema.sql', mode='r', encoding='utf-8') as f:
                db.cursor().executescript(f.read())
            
            # Hash seed passwords
            cursor = db.cursor()
            cursor.execute("SELECT id, password FROM users")
            users = cursor.fetchall()
            for u in users:
                user_id = u['id']
                raw_pwd = u['password']
                if not (raw_pwd.startswith('pbkdf2:') or raw_pwd.startswith('scrypt:')):
                    hashed = generate_password_hash(raw_pwd)
                    cursor.execute("UPDATE users SET password = ? WHERE id = ?", (hashed, user_id))
            db.commit()
            print("Database initialized and passwords auto-hashed.")
        else:
            # Declarative idempotent schema migrations
            migrations = {
                'users': [
                    ('phone', 'TEXT'),
                    ('email', 'TEXT'),
                    ('permissions', 'TEXT'),
                    ('profile_image', 'TEXT'),
                    ('reset_code', 'TEXT'),
                    ('reset_code_expires', 'DATETIME'),
                    ('reset_requested', 'INTEGER DEFAULT 0'),
                    ('reset_attempts', 'INTEGER DEFAULT 0'),
                    ('failed_attempts', 'INTEGER DEFAULT 0'),
                    ('locked_until', 'TEXT'),
                ],
                'tasks': [
                    ('photo_location', 'TEXT'),
                ],
                'protocols': [
                    ('name_fr', 'TEXT'), ('description_fr', 'TEXT'), ('steps_fr', 'TEXT'),
                    ('name_ar', 'TEXT'), ('description_ar', 'TEXT'), ('steps_ar', 'TEXT'),
                ],
            }
            for table, cols in migrations.items():
                cursor.execute(f"PRAGMA table_info({table})")
                existing = {col[1] for col in cursor.fetchall()}
                for col_name, col_def in cols:
                    if col_name not in existing:
                        try:
                            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                            if table == 'users' and col_name == 'failed_attempts' and 'failed_login_attempts' in existing:
                                cursor.execute("UPDATE users SET failed_attempts = failed_login_attempts")
                            db.commit()
                            logger.info('Migration: Added %s.%s', table, col_name)
                        except Exception as e:
                            logger.error('Migration error (%s.%s): %s', table, col_name, e)

        # --- Persist-sessions migration: create sessions table if missing ---
        db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_json TEXT NOT NULL,
                last_activity TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        db.commit()
        rows = db.execute("SELECT * FROM sessions").fetchall()
        with SESSIONS_LOCK:
            for row in rows:
                try:
                    sess = parse_session_row(row)
                    if not is_session_expired(sess):
                        ACTIVE_SESSIONS[row['token']] = sess
                except Exception:
                    pass
        now = datetime.datetime.now()
        inactivity_cutoff = (now - datetime.timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
        created_cutoff = (now - datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
        db.execute(
            "DELETE FROM sessions WHERE last_activity < ? OR created_at < ?",
            (inactivity_cutoff, created_cutoff)
        )
        db.commit()
        logger.info('Sessions restored: %d active session(s)', len(ACTIVE_SESSIONS))

# --- Authentication Helpers ---
def get_current_user():
    if hasattr(g, '_current_user_resolved'):
        return g._current_user

    token = _get_bearer_token()
    if not token:
        g._current_user_resolved = True
        g._current_user = None
        return None

    with SESSIONS_LOCK:
        session = ACTIVE_SESSIONS.get(token)

    if session is None:
        # Try to restore session from DB
        try:
            db = get_db()
            row = db.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
            if row:
                sess = parse_session_row(row)
                if not is_session_expired(sess):
                    with SESSIONS_LOCK:
                        ACTIVE_SESSIONS[token] = sess
                    session = sess
        except Exception as e:
            logger.error('Error restoring session from DB: %s', str(e))

    if session is not None:
        # Check both inactivity timeout (15 min) and absolute max-age (8 hours)
        if is_session_expired(session):
            logger.info('Session expired for token (inactivity or shift end), removing.')
            with SESSIONS_LOCK:
                ACTIVE_SESSIONS.pop(token, None)
            try:
                db = get_db()
                db.execute("DELETE FROM sessions WHERE token = ?", (token,))
                db.commit()
            except Exception:
                pass
            g._current_user_resolved = True
            g._current_user = None
            return None

        # Verify user is still active and approved in DB
        try:
            db = get_db()
            uid = session['user']['id']
            urow = db.execute("SELECT is_active, is_approved FROM users WHERE id = ?", (uid,)).fetchone()
            if not urow or not urow['is_active'] or not urow['is_approved']:
                logger.info('Revoking session for deactivated/unapproved user id=%s', uid)
                with SESSIONS_LOCK:
                    ACTIVE_SESSIONS.pop(token, None)
                db.execute("DELETE FROM sessions WHERE token = ?", (token,))
                db.commit()
                g._current_user_resolved = True
                g._current_user = None
                return None
        except Exception as e:
            logger.error('Error verifying active user for session: %s', str(e))

        now = datetime.datetime.now()
        with SESSIONS_LOCK:
            session['last_activity'] = now
        # Persist updated last_activity to DB so it survives restarts
        try:
            db = get_db()
            db.execute(
                "UPDATE sessions SET last_activity = ? WHERE token = ?",
                (now.strftime('%Y-%m-%d %H:%M:%S'), token)
            )
            db.commit()
        except Exception:
            pass
        g._current_user_resolved = True
        g._current_user = session['user']
        return session['user']

    g._current_user_resolved = True
    g._current_user = None
    return None


ALL_SCREEN_PERMISSIONS = [
    'dashboard', 'tasks', 'inventory', 'protocols',
    'facility', 'users', 'audit', 'reports', 'waha'
]

DEFAULT_ROLE_PERMISSIONS = {
    'coordinator': list(ALL_SCREEN_PERMISSIONS),
    'supervisor': ['dashboard', 'tasks', 'inventory', 'protocols', 'facility', 'reports'],
    'worker': ['dashboard', 'tasks'],
    'validator': ['dashboard', 'tasks'],
}


def _parse_user_permissions(raw):
    """Parse JSON list of allowed screen keys from DB, or return None for role defaults."""
    if not raw:
        return None
    if isinstance(raw, list):
        valid = [p for p in raw if p in ALL_SCREEN_PERMISSIONS]
        return valid
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [p for p in parsed if p in ALL_SCREEN_PERMISSIONS]
    except Exception:
        pass
    return None


def login_required(roles=None, permission=None):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = get_current_user()
            if not user:
                return jsonify({'message': 'Unauthorized. Please log in.'}), 401
            if user['role'] == 'coordinator':
                return f(*args, **kwargs)
            custom_perms = user.get('permissions')
            if permission and isinstance(custom_perms, list):
                if permission in custom_perms:
                    return f(*args, **kwargs)
                return jsonify({'message': 'Forbidden. Screen access not permitted.'}), 403
            if roles and user['role'] not in roles:
                return jsonify({'message': 'Forbidden. Insufficient permissions.'}), 403
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def log_audit(user_id, username, role, action, details=None):
    """Logs system events to the audit trail table using active request database connection or fallback."""
    if has_app_context():
        try:
            db = get_db()
            db.execute(
                "INSERT INTO audit_logs (user_id, username, role, action, details) VALUES (?, ?, ?, ?, ?)",
                (user_id, username, role, action, details)
            )
        except Exception as e:
            logger.error('Audit Log Error (in request context): %s', str(e))
    else:
        try:
            db = sqlite3.connect(DATABASE, timeout=15.0)
            db.execute("PRAGMA busy_timeout = 15000;")
            db.execute(
                "INSERT INTO audit_logs (user_id, username, role, action, details) VALUES (?, ?, ?, ?, ?)",
                (user_id, username, role, action, details)
            )
            db.commit()
            db.close()
        except Exception as e:
            logger.error('Audit Log Error (no request context): %s', str(e))

# --- Automatic Backup System ---
def backup_db():
    """Performs an online SQLite database backup using sqlite3.Connection.backup(), keeping only the last 10 backups."""
    try:
        os.makedirs('backups', exist_ok=True)
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_file = os.path.join('backups', f"database_{timestamp}.db")
        src_conn = sqlite3.connect(DATABASE, timeout=15.0)
        dst_conn = sqlite3.connect(backup_file)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        # Remove old backups if exceeding 10
        backups = sorted([f for f in os.listdir('backups') if f.endswith('.db')])
        while len(backups) > 10:
            os.remove(os.path.join('backups', backups.pop(0)))
        logger.info('Automatic backup created: %s', backup_file)
    except Exception as e:
        logger.error('Backup Error: %s', str(e))

def backup_scheduler():
    """Runs in a background thread to back up the database every 24 hours."""
    while True:
        time.sleep(24 * 3600)  # Wait 24 hours
        backup_db()

# --- Page Routes ---
@app.route('/')
def index_page():
    return render_template('index.html')

@app.route('/static/uploads/<path:filename>')
def serve_uploads(filename):
    resp = send_from_directory('static/uploads', filename, max_age=31536000)
    resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return resp

# --- Auth API ---
@app.route('/api/auth/login', methods=['POST'])
@limiter.limit('10 per minute')
def auth_login():
    """Authenticate a user with enhanced security:
    - Case-insensitive, trimmed username/password
    - Explicit 'Username not found' vs 'Wrong password' errors
    - 5-minute auto-expiring lockout after 5 failed attempts
    - MM:SS countdown in lockout message
    - Auto-unlock when lockout timer has naturally expired
    - Resets failed_attempts to 0 on successful login
    """
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    password = _clean_str(data.get('password'))

    if not username or not password:
        return jsonify({'message': 'Missing username or password.'}), 400

    db = get_db()

    # --- Step 1: Case-insensitive username lookup ---
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND is_active = 1",
        (username,)
    ).fetchone()

    # --- Step 2: Username not found ---
    if not user:
        logger.warning('Login attempt for unknown username: %s', username)
        return jsonify({'message': 'Username not found.'}), 401

    now = datetime.datetime.now()

    # --- Step 3: Check if account is locked ---
    if user['locked_until']:
        try:
            locked_until_dt = datetime.datetime.strptime(user['locked_until'], '%Y-%m-%d %H:%M:%S')
            if now < locked_until_dt:
                # Still locked — calculate remaining time and return countdown
                remaining_seconds = int((locked_until_dt - now).total_seconds())
                mins, secs = divmod(remaining_seconds, 60)
                countdown = f"{mins:02d}:{secs:02d}"
                logger.warning('Blocked login attempt for locked account: %s (%s remaining)', username, countdown)
                return jsonify({
                    'message': f'Account temporarily locked due to multiple failed attempts. Please try again in {countdown} minutes.',
                    'locked': True,
                    'seconds_remaining': remaining_seconds
                }), 403
            else:
                # Lockout has naturally expired — auto-unlock and reset
                logger.info('Lockout expired for %s — auto-unlocking.', username)
                db.execute(
                    "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
                    (user['id'],)
                )
                db.commit()
                # Re-fetch fresh user row after reset
                user = db.execute(
                    "SELECT * FROM users WHERE id = ?", (user['id'],)
                ).fetchone()
        except (ValueError, TypeError):
            # Malformed locked_until — clear it defensively
            db.execute("UPDATE users SET locked_until = NULL WHERE id = ?", (user['id'],))
            db.commit()

    # --- Step 4: Check approval status ---
    if not user['is_approved']:
        logger.warning('Login attempt for unapproved account: %s', username)
        return jsonify({'message': 'Account pending coordinator approval.'}), 403

    # --- Step 5: Verify password ---
    if check_password_hash(user['password'], password):
        # SUCCESS — reset failed_attempts and create session
        db.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
            (user['id'],)
        )

        token = generate_secure_token()
        user_data = {
            'id': user['id'],
            'username': user['username'],
            'name': user['name'],
            'role': user['role'],
            'language': user['language'],
            'phone': user['phone'],
            'email': user['email'],
            'permissions': _parse_user_permissions(user['permissions']),
            'profile_image': user['profile_image']
        }
        sess = make_session(user_data)
        with SESSIONS_LOCK:
            ACTIVE_SESSIONS[token] = sess
        now_str = sess['created_at'].strftime('%Y-%m-%d %H:%M:%S')
        db.execute(
            "INSERT OR REPLACE INTO sessions (token, user_json, last_activity, created_at) VALUES (?, ?, ?, ?)",
            (token, json.dumps(user_data), now_str, now_str)
        )
        logger.info('Successful login: %s (%s)', user['username'], user['role'])
        log_audit(user['id'], user['username'], user['role'], 'LOGIN', 'Standard user login')
        db.commit()
        return jsonify({'user': user_data, 'token': token})

    # --- Step 6: Wrong password — atomically increment failed_attempts ---
    MAX_ATTEMPTS = 5
    LOCKOUT_MINUTES = 5
    db.execute(
        "UPDATE users SET failed_attempts = COALESCE(failed_attempts, 0) + 1 WHERE id = ?",
        (user['id'],)
    )
    row_att = db.execute("SELECT failed_attempts FROM users WHERE id = ?", (user['id'],)).fetchone()
    current_attempts = row_att['failed_attempts'] if row_att else 1

    if current_attempts >= MAX_ATTEMPTS:
        # Lock the account for 5 minutes
        locked_until_dt = now + datetime.timedelta(minutes=LOCKOUT_MINUTES)
        locked_until_str = locked_until_dt.strftime('%Y-%m-%d %H:%M:%S')
        db.execute(
            "UPDATE users SET locked_until = ? WHERE id = ?",
            (locked_until_str, user['id'])
        )
        db.commit()
        logger.warning('Account locked after %d failed attempts: %s', MAX_ATTEMPTS, username)
        return jsonify({
            'message': f'Account temporarily locked due to multiple failed attempts. Please try again in 05:00 minutes.',
            'locked': True,
            'seconds_remaining': LOCKOUT_MINUTES * 60
        }), 403
    else:
        remaining = MAX_ATTEMPTS - current_attempts
        db.commit()
        logger.warning('Failed login attempt %d/%d for user: %s', current_attempts, MAX_ATTEMPTS, username)
        return jsonify({
            'message': f'Incorrect password. You have {remaining} attempt(s) remaining.',
            'attempts_remaining': remaining
        }), 401


@app.route('/api/auth/logout', methods=['POST'])
@login_required()
def auth_logout():
    """Invalidate the caller's current bearer token in memory and persistent storage."""
    token = _get_bearer_token()
    current_user = get_current_user()
    if token:
        with SESSIONS_LOCK:
            ACTIVE_SESSIONS.pop(token, None)
        db = get_db()
        db.execute("DELETE FROM sessions WHERE token = ?", (token,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'LOGOUT', 'User signed out')
        db.commit()
    return jsonify({'message': 'Logged out successfully'})


@app.route('/api/auth/register', methods=['POST'])
@limiter.limit('10 per hour')
def auth_register():
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    password = data.get('password') if isinstance(data.get('password'), str) else ''
    name = _clean_str(data.get('name'))
    role = _clean_str(data.get('role')).lower()

    if not username or not password or not name or not role:
        return jsonify({'message': 'Missing required registration fields'}), 400
    if role not in SELF_REGISTER_ROLES:
        return jsonify({'message': 'Invalid role for self-registration. Allowed roles: supervisor, worker, validator.'}), 403
    if len(password) < 8:
        return jsonify({'message': 'Password must be at least 8 characters long'}), 400

    db = get_db()
    existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()
    if existing:
        return jsonify({'message': 'Username already exists'}), 400

    is_approved = 0 if role == 'supervisor' else 1
    hashed_pwd = generate_password_hash(password)

    cursor = db.cursor()
    cursor.execute(
        "INSERT INTO users (username, password, name, role, is_approved) VALUES (?, ?, ?, ?, ?)",
        (username, hashed_pwd, name, role, is_approved)
    )
    new_user_id = cursor.lastrowid
    log_audit(new_user_id, username, role, 'REGISTER', f"Registered as {role} (approved: {is_approved})")
    db.commit()
    return jsonify({'message': 'Registration successful', 'pending_approval': not is_approved})


@app.route('/api/auth/request_reset', methods=['POST'])
@limiter.limit('5 per hour')
def auth_request_reset():
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    name = _clean_str(data.get('name'))

    if not username or not name:
        return jsonify({'message': 'Missing username or name'}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND is_active = 1",
        (username, name)
    ).fetchone()

    if not user:
        return jsonify({'message': 'Verification failed. Username and Full Name do not match our records.'}), 404

    db.execute("UPDATE users SET reset_requested = 1 WHERE id = ?", (user['id'],))
    log_audit(user['id'], user['username'], user['role'], 'REQUEST_RESET', 'Requested password/PIN reset from Coordinator')
    db.commit()
    return jsonify({'message': 'Reset request submitted successfully. Contact coordinator for the reset code.'})


def _verify_manual_reset_code(db, user, reset_code: str):
    """Verify a coordinator-issued reset code with expiry and 5-attempt lockout.
    Returns (ok: bool, error_response_tuple_or_None).
    """
    if not user['reset_code']:
        return False, (jsonify({'message': 'Verification failed. Username, Full Name, or Reset Code do not match.'}), 404)

    if user['reset_code_expires']:
        try:
            expires_dt = datetime.datetime.strptime(user['reset_code_expires'], '%Y-%m-%d %H:%M:%S')
            if datetime.datetime.now() > expires_dt:
                db.execute(
                    "UPDATE users SET reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?",
                    (user['id'],)
                )
                db.commit()
                return False, (jsonify({'message': 'Reset code has expired.'}), 400)
        except (ValueError, TypeError):
            pass

    stored = user['reset_code']
    is_hashed = stored.startswith('pbkdf2:') or stored.startswith('scrypt:')
    matched = check_password_hash(stored, reset_code) if is_hashed else (stored == reset_code)
    if not matched:
        db.execute("UPDATE users SET reset_attempts = COALESCE(reset_attempts, 0) + 1 WHERE id = ?", (user['id'],))
        att_row = db.execute("SELECT reset_attempts FROM users WHERE id = ?", (user['id'],)).fetchone()
        attempts = att_row['reset_attempts'] if att_row else 1
        if attempts >= 5:
            db.execute(
                "UPDATE users SET reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?",
                (user['id'],)
            )
            log_audit(user['id'], user['username'], user['role'], 'RESET_CODE_LOCKED', 'Reset code invalidated after 5 failed attempts')
            db.commit()
            return False, (jsonify({'message': 'Too many invalid attempts. Reset code has been invalidated.'}), 400)
        db.commit()
        return False, (jsonify({'message': 'Verification failed. Username, Full Name, or Reset Code do not match.'}), 404)

    return True, None


@app.route('/api/auth/recover', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_recover():
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    name = _clean_str(data.get('name'))
    reset_code = _clean_str(data.get('reset_code'))

    if not username or not name or not reset_code:
        return jsonify({'message': 'Missing username, name, or reset code'}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND is_active = 1",
        (username, name)
    ).fetchone()

    if not user:
        return jsonify({'message': 'Verification failed. Username, Full Name, or Reset Code do not match.'}), 404

    ok, err = _verify_manual_reset_code(db, user, reset_code)
    if not ok:
        return err

    return jsonify({
        'status': 'success',
        'role': user['role'],
        'requires_reset': True
    })


@app.route('/api/auth/reset_password', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_reset_password():
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    name = _clean_str(data.get('name'))
    reset_code = _clean_str(data.get('reset_code'))
    new_password = data.get('new_password') if isinstance(data.get('new_password'), str) else ''

    if not username or not name or not reset_code or not new_password:
        return jsonify({'message': 'Missing required fields'}), 400
    if len(new_password) < 8:
        return jsonify({'message': 'New password must be at least 8 characters long'}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND is_active = 1",
        (username, name)
    ).fetchone()

    if not user:
        return jsonify({'message': 'Verification failed. User or reset code not found.'}), 404

    ok, err = _verify_manual_reset_code(db, user, reset_code)
    if not ok:
        return err

    hashed_pwd = generate_password_hash(new_password)
    db.execute(
        "UPDATE users SET password = ?, reset_code = NULL, reset_code_expires = NULL, "
        "reset_requested = 0, reset_attempts = 0, failed_attempts = 0, locked_until = NULL WHERE id = ?",
        (hashed_pwd, user['id'])
    )
    _revoke_user_sessions(db, user['id'])
    log_audit(user['id'], user['username'], user['role'], 'RESET_PASSWORD', 'Password reset via coordinator reset code')
    db.commit()
    return jsonify({'message': 'Password reset successfully!'})


def _revoke_user_sessions(db, user_id, keep_token=None):
    """Immediately revoke all in-memory and persisted sessions for a given user (optionally keeping one token)."""
    with SESSIONS_LOCK:
        tokens_to_remove = [
            t for t, s in list(ACTIVE_SESSIONS.items())
            if s['user']['id'] == user_id and t != keep_token
        ]
        for t in tokens_to_remove:
            ACTIVE_SESSIONS.pop(t, None)
    rows = db.execute("SELECT token, user_json FROM sessions").fetchall()
    for r in rows:
        if r['token'] == keep_token:
            continue
        try:
            if json.loads(r['user_json']).get('id') == user_id:
                db.execute("DELETE FROM sessions WHERE token = ?", (r['token'],))
        except Exception:
            pass


def _sync_user_sessions(db, user_id, updated_user_data):
    """Synchronize updated user profile/role/permissions across all active in-memory and persisted sessions."""
    serialized = json.dumps(updated_user_data)
    with SESSIONS_LOCK:
        for token, session in list(ACTIVE_SESSIONS.items()):
            if session['user']['id'] == user_id:
                session['user'] = dict(updated_user_data)
    rows = db.execute("SELECT token, user_json FROM sessions").fetchall()
    for r in rows:
        try:
            if json.loads(r['user_json']).get('id') == user_id:
                db.execute("UPDATE sessions SET user_json = ? WHERE token = ?", (serialized, r['token']))
        except Exception:
            pass


@app.route('/api/auth/coordinator_forgot', methods=['POST'])
@limiter.limit('10 per 15 minutes')
def auth_coordinator_forgot():
    """Send a cryptographically secure, hashed 6-digit OTP (10-min expiry) to a Coordinator's Gmail and/or WhatsApp."""
    import secrets
    data = request.json or {}
    identifier = (data.get('identifier') or data.get('username') or '').strip()
    channel = (data.get('channel') or 'both').strip().lower()
    if channel not in ('both', 'email', 'whatsapp'):
        channel = 'both'

    # Generic response prevents username/email enumeration
    generic_msg = 'If a matching coordinator account with recovery configured exists, a 6-digit verification code has been sent.'
    if not identifier:
        return jsonify({'message': 'Username or Gmail address is required'}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE is_active = 1 "
        "AND (LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?))",
        (identifier, identifier)
    ).fetchone()

    if not user:
        return jsonify({'message': generic_msg}), 200

    otp = f"{secrets.randbelow(900000) + 100000}"
    otp_hash = generate_password_hash(otp)
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S')
    lang = user['language'] or 'en'

    sent_channels = []
    errors = []
    if channel in ('both', 'email'):
        if user['email']:
            email_cfg = load_email_settings(db)
            if email_cfg.get('smtp_enabled') == '1' and email_cfg.get('smtp_email') and email_cfg.get('smtp_password'):
                subj, body = build_recovery_otp_email(lang, user['username'], otp, expires_minutes=10)
                ok, detail = send_email_tls(email_cfg, user['email'], subj, body)
                if ok:
                    sent_channels.append('email')
                else:
                    logger.warning('Coordinator recovery email failed for %s: %s', user['username'], detail)
                    errors.append(detail)
            else:
                errors.append('Gmail SMTP is not enabled/configured in My Profile -> Coordinator Gmail Recovery.')
        elif channel == 'email':
            errors.append('No Gmail address is saved on this account.')

    if channel in ('both', 'whatsapp'):
        if user['phone']:
            waha_cfg = load_waha_settings(db)
            if waha_cfg.get('waha_enabled') == '1':
                wa_msg = build_recovery_otp_whatsapp(lang, user['username'], otp, expires_minutes=10)
                ok, detail = send_whatsapp_text(waha_cfg, user['phone'], wa_msg)
                if ok:
                    sent_channels.append('whatsapp')
                else:
                    logger.warning('Coordinator recovery WhatsApp failed for %s: %s', user['username'], detail)
                    errors.append(detail)
            else:
                errors.append('WhatsApp (WAHA) notifications are not enabled.')
        elif channel == 'whatsapp':
            errors.append('No WhatsApp phone number is saved on this account.')

    if sent_channels:
        db.execute(
            "UPDATE users SET reset_code = ?, reset_code_expires = ?, reset_attempts = 0 WHERE id = ?",
            (otp_hash, expires_at, user['id'])
        )
        log_audit(
            user['id'], user['username'], user['role'], 'COORDINATOR_RECOVERY_SENT',
            f"6-digit hashed OTP dispatched via {', '.join(sent_channels)}"
        )
        db.commit()
        return jsonify({'message': generic_msg}), 200

    err_detail = ' '.join(errors) if errors else 'No recovery email or WhatsApp channel is configured for this account.'
    return jsonify({'message': err_detail}), 400


@app.route('/api/auth/coordinator_reset', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_coordinator_reset():
    """Verify hashed 6-digit OTP (max 5 attempts, 10-min expiry), set strong password, and revoke all sessions."""
    data = _get_json_body()
    identifier = _clean_str(data.get('identifier') or data.get('username'))
    reset_code = _clean_str(data.get('reset_code'))
    new_password = data.get('new_password') if isinstance(data.get('new_password'), str) else ''

    if not identifier or not reset_code or not new_password:
        return jsonify({'message': 'Username/email, 6-digit code, and new password are required'}), 400
    if len(new_password) < 8:
        return jsonify({'message': 'New password must be at least 8 characters long'}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE is_active = 1 "
        "AND (LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?))",
        (identifier, identifier)
    ).fetchone()

    if not user or not user['reset_code']:
        return jsonify({'message': 'Invalid or expired recovery code.'}), 400

    if user['reset_code_expires']:
        expires_dt = datetime.datetime.strptime(user['reset_code_expires'], '%Y-%m-%d %H:%M:%S')
        if datetime.datetime.now() > expires_dt:
            db.execute("UPDATE users SET reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?", (user['id'],))
            db.commit()
            return jsonify({'message': 'Recovery code has expired. Please request a new one.'}), 400

    stored = user['reset_code']
    is_valid = check_password_hash(stored, reset_code) if (stored.startswith('pbkdf2:') or stored.startswith('scrypt:')) else False
    if not is_valid:
        db.execute("UPDATE users SET reset_attempts = COALESCE(reset_attempts, 0) + 1 WHERE id = ?", (user['id'],))
        att_row = db.execute("SELECT reset_attempts FROM users WHERE id = ?", (user['id'],)).fetchone()
        attempts = att_row['reset_attempts'] if att_row else 1
        if attempts >= 5:
            db.execute("UPDATE users SET reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?", (user['id'],))
            log_audit(user['id'], user['username'], user['role'], 'COORDINATOR_RECOVERY_LOCKED', 'OTP invalidated after 5 failed attempts')
            db.commit()
            return jsonify({'message': 'Too many invalid attempts. Recovery code has been invalidated; please request a new one.'}), 400
        db.commit()
        return jsonify({'message': f'Invalid recovery code. {5 - attempts} attempt(s) remaining.'}), 400

    hashed_pwd = generate_password_hash(new_password)
    db.execute(
        "UPDATE users SET password = ?, reset_code = NULL, reset_code_expires = NULL, "
        "reset_requested = 0, reset_attempts = 0, failed_attempts = 0, locked_until = NULL WHERE id = ?",
        (hashed_pwd, user['id'])
    )
    _revoke_user_sessions(db, user['id'])
    log_audit(user['id'], user['username'], user['role'], 'COORDINATOR_SELF_PASSWORD_RESET', 'Password reset via verified Gmail/WhatsApp OTP; all sessions revoked')
    db.commit()
    return jsonify({'message': 'Password reset successfully! All previous sessions were signed out.'})


# --- User Management API (Coordinator for writes; Supervisor can read active directory for task assignment) ---
@app.route('/api/users', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor'], permission='users')
def users_list_create():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        if current_user['role'] == 'coordinator':
            rows = db.execute(
                "SELECT id, username, name, role, phone, email, permissions, is_approved, is_active, profile_image, reset_requested, created_at FROM users"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d['permissions'] = _parse_user_permissions(d.get('permissions'))
                out.append(d)
            return jsonify(out)
        # Non-coordinator (e.g. supervisor): return only active, approved directory entries without sensitive fields
        rows = db.execute(
            "SELECT id, username, name, role, profile_image FROM users WHERE is_active = 1 AND is_approved = 1"
        ).fetchall()
        return jsonify([dict(r) for r in rows])

    # POST (Coordinator only)
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden. Only coordinators can create users.'}), 403
    data = _get_json_body()
    username = _clean_str(data.get('username'))
    password = data.get('password') if isinstance(data.get('password'), str) else ''
    name = _clean_str(data.get('name'))
    role = _clean_str(data.get('role')).lower()
    phone = _clean_str(data.get('phone')) or None
    email = _clean_str(data.get('email')) or None
    perms_list = _parse_user_permissions(data.get('permissions')) if 'permissions' in data else None
    perms_json = json.dumps(perms_list) if perms_list is not None else None

    if not username or not password or not name or not role:
        return jsonify({'message': 'Missing required user fields'}), 400
    if role not in VALID_ROLES:
        return jsonify({'message': f'Invalid role. Allowed roles: {", ".join(VALID_ROLES)}'}), 400
    if len(password) < 8:
        return jsonify({'message': 'Password must be at least 8 characters long'}), 400

    existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()
    if existing:
        return jsonify({'message': 'Username already exists'}), 400

    hashed_pwd = generate_password_hash(password)
    db.execute(
        "INSERT INTO users (username, password, name, role, phone, email, permissions, is_approved) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (username, hashed_pwd, name, role, phone, email, perms_json)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_USER', f"Created user {username} ({role})")
    db.commit()
    return jsonify({'message': 'User created successfully'})

@app.route('/api/users/<int:user_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator'], permission='users')
def users_update_delete(user_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden. Only coordinators can modify users.'}), 403

    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        return jsonify({'message': 'User not found'}), 404

    if request.method == 'PUT':
        data = _get_json_body()
        name = _clean_str(data.get('name')) if 'name' in data else user['name']
        if not name:
            return jsonify({'message': 'Name cannot be empty'}), 400
        username = _clean_str(data.get('username')) if 'username' in data else None
        role = _clean_str(data.get('role')).lower() if 'role' in data else user['role']
        if role not in VALID_ROLES:
            return jsonify({'message': f'Invalid role. Allowed roles: {", ".join(VALID_ROLES)}'}), 400
        is_active = int(bool(data['is_active'])) if 'is_active' in data else user['is_active']
        password = data.get('password') if isinstance(data.get('password'), str) and data.get('password') else None
        if password and len(password) < 8:
            return jsonify({'message': 'Password must be at least 8 characters long'}), 400

        # Prevent self-demotion or self-deactivation
        if user_id == current_user['id'] and (role != 'coordinator' or not is_active):
            return jsonify({'message': 'Coordinators cannot demote or deactivate their own account'}), 400
        # Prevent demoting/deactivating the last active coordinator
        if user['role'] == 'coordinator' and user['is_active'] and (role != 'coordinator' or not is_active):
            active_coords = db.execute(
                "SELECT COUNT(*) as cnt FROM users WHERE role = 'coordinator' AND is_active = 1 AND id != ?",
                (user_id,)
            ).fetchone()['cnt']
            if active_coords == 0:
                return jsonify({'message': 'Cannot demote or deactivate the last active coordinator'}), 400

        phone = (_clean_str(data.get('phone')) or None) if 'phone' in data else user['phone']
        email = (_clean_str(data.get('email')) or None) if 'email' in data else user['email']
        if 'permissions' in data:
            if data['permissions'] is None:
                perms_json = None
            else:
                parsed_p = _parse_user_permissions(data['permissions'])
                perms_json = json.dumps(parsed_p) if parsed_p is not None else None
        else:
            perms_json = user['permissions']
        profile_image_b64 = data.get('profile_image')

        updated_username = username if username else user['username']
        if not updated_username:
            return jsonify({'message': 'Username cannot be empty'}), 400

        # Check if username is already taken by another user
        if updated_username.lower() != user['username'].lower():
            existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?) AND id != ?", (updated_username, user_id)).fetchone()
            if existing:
                return jsonify({'message': 'Username is already taken'}), 400

        profile_image_fn = user['profile_image']
        if profile_image_b64:
            saved_img = save_base64_image(profile_image_b64, 'profile_avatar')
            if not saved_img:
                return jsonify({'message': 'Invalid or oversized profile image'}), 400
            profile_image_fn = saved_img

        if password:
            hashed_pwd = generate_password_hash(password)
            db.execute("UPDATE users SET username=?, name=?, role=?, phone=?, email=?, permissions=?, is_active=?, password=?, profile_image=? WHERE id=?",
                       (updated_username, name, role, phone, email, perms_json, is_active, hashed_pwd, profile_image_fn, user_id))
        else:
            db.execute("UPDATE users SET username=?, name=?, role=?, phone=?, email=?, permissions=?, is_active=?, profile_image=? WHERE id=?",
                       (updated_username, name, role, phone, email, perms_json, is_active, profile_image_fn, user_id))

        # Revoke or synchronize active sessions
        if not is_active:
            _revoke_user_sessions(db, user_id)
        else:
            if password:
                keep_tok = _get_bearer_token() if user_id == current_user['id'] else None
                _revoke_user_sessions(db, user_id, keep_token=keep_tok)
            fresh_user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if fresh_user:
                updated_user_data = {
                    'id': fresh_user['id'],
                    'username': fresh_user['username'],
                    'name': fresh_user['name'],
                    'role': fresh_user['role'],
                    'language': fresh_user['language'],
                    'phone': fresh_user['phone'],
                    'email': fresh_user['email'],
                    'permissions': _parse_user_permissions(fresh_user['permissions']),
                    'profile_image': fresh_user['profile_image']
                }
                _sync_user_sessions(db, user_id, updated_user_data)

        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_USER', f"Updated user {updated_username}")
        db.commit()
        return jsonify({'message': 'User updated successfully'})

    # DELETE (Soft Deactivate)
    if user_id == current_user['id']:
        return jsonify({'message': 'Coordinators cannot deactivate their own account'}), 400
    if user['role'] == 'coordinator' and user['is_active']:
        active_coords = db.execute(
            "SELECT COUNT(*) as cnt FROM users WHERE role = 'coordinator' AND is_active = 1 AND id != ?",
            (user_id,)
        ).fetchone()['cnt']
        if active_coords == 0:
            return jsonify({'message': 'Cannot deactivate the last active coordinator'}), 400

    db.execute("UPDATE users SET is_active = 0 WHERE id = ?", (user_id,))
    _revoke_user_sessions(db, user_id)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DEACTIVATE_USER', f"Deactivated user {user['username']}")
    db.commit()
    return jsonify({'message': 'User deactivated successfully'})


@app.route('/api/users/<int:user_id>/reset_code', methods=['POST'])
@login_required(['coordinator'], permission='users')
def users_generate_reset_code(user_id):
    import secrets
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden. Only coordinators can generate reset codes.'}), 403

    user = db.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,)).fetchone()
    if not user:
        return jsonify({'message': 'User not found or inactive'}), 404

    code = f"{secrets.randbelow(900000) + 100000}"
    code_hash = generate_password_hash(code)
    expires_at = (datetime.datetime.now() + datetime.timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')

    db.execute(
        "UPDATE users SET reset_code = ?, reset_code_expires = ?, reset_requested = 0, reset_attempts = 0 WHERE id = ?",
        (code_hash, expires_at, user_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'GENERATE_RESET_CODE', f"Generated reset code for {user['username']}")
    db.commit()
    return jsonify({'reset_code': code})


@app.route('/api/users/approve/<int:user_id>', methods=['POST'])
@login_required(['coordinator'], permission='users')
def users_approve(user_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden. Only coordinators can approve or reject registrations.'}), 403

    data = _get_json_body()
    approve = data.get('approve', True)

    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        return jsonify({'message': 'User not found'}), 404

    if approve:
        db.execute("UPDATE users SET is_approved = 1 WHERE id = ?", (user_id,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'APPROVE_USER', f"Approved user {user['username']}")
        db.commit()
        return jsonify({'message': 'User approved successfully'})
    else:
        if user['is_approved']:
            return jsonify({'message': 'Cannot reject an already approved user; deactivate them instead'}), 400
        _revoke_user_sessions(db, user_id)
        db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'REJECT_USER', f"Rejected registration for {user['username']}")
        db.commit()
        return jsonify({'message': 'User registration rejected and removed'})

@app.route('/api/users/profile', methods=['PUT'])
@login_required()
def update_profile():
    user = get_current_user()
    if not user:
        return jsonify({'message': 'Unauthorized'}), 401

    data = _get_json_body()
    name = _clean_str(data.get('name')) if 'name' in data else None
    username = _clean_str(data.get('username')) if 'username' in data else None
    password = data.get('password') if isinstance(data.get('password'), str) and data.get('password') else None
    current_password = data.get('current_password') if isinstance(data.get('current_password'), str) else None
    profile_image_b64 = data.get('profile_image')

    db = get_db()
    db_user = db.execute("SELECT * FROM users WHERE id = ?", (user['id'],)).fetchone()
    if not db_user:
        return jsonify({'message': 'User not found'}), 404

    if password:
        if len(password) < 8:
            return jsonify({'message': 'Password must be at least 8 characters long'}), 400
        if current_password is not None and not check_password_hash(db_user['password'], current_password):
            return jsonify({'message': 'Current password is incorrect'}), 403

    updated_name = name if name else db_user['name']
    updated_username = username if username else db_user['username']
    updated_phone = (_clean_str(data.get('phone')) or None) if 'phone' in data else db_user['phone']
    updated_email = (_clean_str(data.get('email')) or None) if 'email' in data else db_user['email']
    updated_profile_image = db_user['profile_image']

    if not updated_username:
        return jsonify({'message': 'Username cannot be empty'}), 400

    # Check if username is already taken by another user
    if updated_username.lower() != db_user['username'].lower():
        existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?) AND id != ?", (updated_username, user['id'])).fetchone()
        if existing:
            return jsonify({'message': 'Username is already taken'}), 400

    if profile_image_b64:
        saved_img = save_base64_image(profile_image_b64, 'profile_avatar')
        if not saved_img:
            return jsonify({'message': 'Invalid or oversized profile image'}), 400
        updated_profile_image = saved_img

    if password:
        hashed_pwd = generate_password_hash(password)
        db.execute("UPDATE users SET username = ?, name = ?, phone = ?, email = ?, password = ?, profile_image = ? WHERE id = ?",
                   (updated_username, updated_name, updated_phone, updated_email, hashed_pwd, updated_profile_image, user['id']))
        # Revoke all OTHER active sessions for this user when password changes
        _revoke_user_sessions(db, user['id'], keep_token=_get_bearer_token())
    else:
        db.execute("UPDATE users SET username = ?, name = ?, phone = ?, email = ?, profile_image = ? WHERE id = ?",
                   (updated_username, updated_name, updated_phone, updated_email, updated_profile_image, user['id']))

    # Update remaining active sessions
    updated_user_data = {
        'id': user['id'],
        'username': updated_username,
        'name': updated_name,
        'role': user['role'],
        'language': user['language'],
        'phone': updated_phone,
        'email': updated_email,
        'permissions': _parse_user_permissions(db_user['permissions']),
        'profile_image': updated_profile_image
    }
    _sync_user_sessions(db, user['id'], updated_user_data)
    log_audit(user['id'], updated_username, user['role'], 'UPDATE_PROFILE', "Updated their own profile details")
    db.commit()

    return jsonify({'message': 'Profile updated successfully', 'user': updated_user_data})

@app.route('/api/users/profile/language', methods=['POST'])
@login_required()
def update_profile_language():
    user = get_current_user()
    if not user:
        return jsonify({'message': 'Unauthorized'}), 401
    data = _get_json_body()
    lang = data.get('language')
    if lang not in ['en', 'fr', 'ar']:
        return jsonify({'message': 'Invalid language choice'}), 400
    db = get_db()
    db.execute("UPDATE users SET language = ? WHERE id = ?", (lang, user['id']))

    updated_user_data = dict(user)
    updated_user_data['language'] = lang
    _sync_user_sessions(db, user['id'], updated_user_data)

    db.commit()
    return jsonify({'message': 'Language updated successfully'})

# --- Facility Hierarchy API ---
@app.route('/api/facility', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor'], permission='facility')
def facility_list_create():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        rows = db.execute("SELECT * FROM facility_nodes WHERE is_active = 1").fetchall()
        return jsonify([dict(r) for r in rows])

    # POST (Coordinator only can create/modify)
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden'}), 403

    data = _get_json_body()
    parent_id = data.get('parent_id') or None
    node_type = _clean_str(data.get('type')).lower()
    name = _clean_str(data.get('name'))
    description = data.get('description') if isinstance(data.get('description'), str) else None
    assigned_protocol_id = data.get('assigned_protocol_id') or None

    if not node_type or not name:
        return jsonify({'message': 'Missing required fields'}), 400
    if node_type not in VALID_FACILITY_TYPES:
        return jsonify({'message': f'Invalid facility type. Allowed: {", ".join(VALID_FACILITY_TYPES)}'}), 400

    if parent_id is not None:
        pnode = db.execute("SELECT id FROM facility_nodes WHERE id = ? AND is_active = 1", (parent_id,)).fetchone()
        if not pnode:
            return jsonify({'message': 'Parent facility node not found'}), 400
    if assigned_protocol_id is not None:
        proto = db.execute("SELECT id FROM protocols WHERE id = ? AND is_active = 1", (assigned_protocol_id,)).fetchone()
        if not proto:
            return jsonify({'message': 'Assigned protocol not found'}), 400

    db.execute(
        "INSERT INTO facility_nodes (parent_id, type, name, description, assigned_protocol_id) VALUES (?, ?, ?, ?, ?)",
        (parent_id, node_type, name, description, assigned_protocol_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_FACILITY_NODE', f"Created node {name} ({node_type})")
    db.commit()
    return jsonify({'message': 'Facility node created successfully'})

@app.route('/api/facility/<int:node_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator'], permission='facility')
def facility_update_delete(node_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden'}), 403

    node = db.execute("SELECT * FROM facility_nodes WHERE id = ?", (node_id,)).fetchone()
    if not node:
        return jsonify({'message': 'Node not found'}), 404

    if request.method == 'PUT':
        data = _get_json_body()
        name = _clean_str(data.get('name')) if 'name' in data else node['name']
        if not name:
            return jsonify({'message': 'Node name cannot be empty'}), 400
        description = data.get('description', node['description'])
        status = _clean_str(data.get('status')).lower() if 'status' in data else node['status']
        if status not in VALID_FACILITY_STATUSES:
            return jsonify({'message': f'Invalid status. Allowed: {", ".join(VALID_FACILITY_STATUSES)}'}), 400

        if 'assigned_protocol_id' in data:
            raw_proto = data.get('assigned_protocol_id')
            actual_protocol = raw_proto if raw_proto not in ('', None) else None
            if actual_protocol is not None:
                proto = db.execute("SELECT id FROM protocols WHERE id = ? AND is_active = 1", (actual_protocol,)).fetchone()
                if not proto:
                    return jsonify({'message': 'Assigned protocol not found'}), 400
        else:
            actual_protocol = node['assigned_protocol_id']

        db.execute(
            "UPDATE facility_nodes SET name = ?, description = ?, status = ?, assigned_protocol_id = ? WHERE id = ?",
            (name, description, status, actual_protocol, node_id)
        )
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_FACILITY_NODE', f"Updated node {name}")
        db.commit()
        return jsonify({'message': 'Facility node updated successfully'})

    # DELETE (Soft delete node and all active descendants to avoid orphaned children)
    to_deactivate = [node_id]
    idx = 0
    while idx < len(to_deactivate):
        curr = to_deactivate[idx]
        idx += 1
        children = db.execute("SELECT id FROM facility_nodes WHERE parent_id = ? AND is_active = 1", (curr,)).fetchall()
        for ch in children:
            if ch['id'] not in to_deactivate:
                to_deactivate.append(ch['id'])
    ph = ','.join('?' * len(to_deactivate))
    db.execute(f"UPDATE facility_nodes SET is_active = 0 WHERE id IN ({ph})", to_deactivate)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_FACILITY_NODE', f"Soft deleted node {node['name']} (+{len(to_deactivate) - 1} descendants)")
    db.commit()
    return jsonify({'message': 'Facility node removed successfully'})

# --- Sanitation Protocol Management API ---
def _validate_protocol_requirements(db, requirements):
    """Validate protocol requirements list; returns (ok, parsed_list_or_error_msg)."""
    if not isinstance(requirements, list):
        return False, 'Requirements must be a list'
    parsed = []
    for r in requirements:
        if not isinstance(r, dict) or 'item_id' not in r or 'quantity_required' not in r:
            return False, 'Each requirement must include item_id and quantity_required'
        qty = _parse_finite_float(r.get('quantity_required'))
        if qty is None or qty <= 0:
            return False, 'Requirement quantity_required must be a positive number'
        item = db.execute("SELECT id FROM inventory WHERE id = ? AND is_active = 1", (r['item_id'],)).fetchone()
        if not item:
            return False, f"Inventory item #{r['item_id']} not found"
        parsed.append((item['id'], qty))
    return True, parsed


@app.route('/api/protocols', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor'], permission='protocols')
def protocols_list_create():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        rows = db.execute("SELECT * FROM protocols WHERE is_active = 1").fetchall()
        protocols_list = []
        for r in rows:
            p_dict = dict(r)
            p_dict['steps'] = json.loads(p_dict['steps'])
            # Deserialize optional language step variants
            for lang_key in ('steps_fr', 'steps_ar'):
                raw = p_dict.get(lang_key)
                p_dict[lang_key] = json.loads(raw) if raw else []

            reqs = db.execute(
                "SELECT pr.quantity_required, i.id as item_id, i.name as item_name, i.unit "
                "FROM protocol_requirements pr JOIN inventory i ON pr.item_id = i.id "
                "WHERE pr.protocol_id = ?", (p_dict['id'],)
            ).fetchall()
            p_dict['requirements'] = [dict(req) for req in reqs]
            protocols_list.append(p_dict)
        return jsonify(protocols_list)

    # POST (Coordinator or Supervisor only)
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403
    data = _get_json_body()
    name = _clean_str(data.get('name'))
    description = data.get('description')
    steps = data.get('steps', [])
    estimated_duration = data.get('estimated_duration')
    requirements = data.get('requirements', [])
    # Trilingual fields (optional)
    name_fr = _clean_str(data.get('name_fr')) or None
    description_fr = data.get('description_fr') or None
    steps_fr = data.get('steps_fr', [])
    name_ar = _clean_str(data.get('name_ar')) or None
    description_ar = data.get('description_ar') or None
    steps_ar = data.get('steps_ar', [])

    if not name or not isinstance(steps, list) or not steps or estimated_duration is None:
        return jsonify({'message': 'Missing required protocol fields'}), 400
    try:
        dur_val = int(estimated_duration)
        if dur_val <= 0:
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({'message': 'Estimated duration must be a positive integer'}), 400

    ok_req, parsed_reqs = _validate_protocol_requirements(db, requirements)
    if not ok_req:
        return jsonify({'message': parsed_reqs}), 400

    cursor = db.cursor()
    cursor.execute(
        "INSERT INTO protocols (name, description, steps, estimated_duration, "
        "name_fr, description_fr, steps_fr, name_ar, description_ar, steps_ar) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (name, description, json.dumps(steps), dur_val,
         name_fr, description_fr, json.dumps(steps_fr) if steps_fr else None,
         name_ar, description_ar, json.dumps(steps_ar) if steps_ar else None)
    )
    protocol_id = cursor.lastrowid

    for item_id, qty_req in parsed_reqs:
        cursor.execute(
            "INSERT INTO protocol_requirements (protocol_id, item_id, quantity_required) VALUES (?, ?, ?)",
            (protocol_id, item_id, qty_req)
        )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_PROTOCOL', f"Created protocol {name}")
    db.commit()
    return jsonify({'message': 'Sanitation protocol created successfully'})

@app.route('/api/protocols/<int:protocol_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'], permission='protocols')
def protocols_update_delete(protocol_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    proto = db.execute("SELECT * FROM protocols WHERE id = ?", (protocol_id,)).fetchone()
    if not proto:
        return jsonify({'message': 'Protocol not found'}), 404

    if request.method == 'PUT':
        data = _get_json_body()
        name = _clean_str(data.get('name')) if 'name' in data else proto['name']
        if not name:
            return jsonify({'message': 'Protocol name cannot be empty'}), 400
        description = data.get('description', proto['description'])
        steps = data.get('steps', json.loads(proto['steps']))
        if not isinstance(steps, list) or not steps:
            return jsonify({'message': 'Protocol steps must be a non-empty list'}), 400
        raw_dur = data.get('estimated_duration', proto['estimated_duration'])
        try:
            dur_val = int(raw_dur)
            if dur_val <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify({'message': 'Estimated duration must be a positive integer'}), 400

        # Trilingual fields (use existing value if key absent from payload)
        name_fr = data.get('name_fr', proto['name_fr']) or None
        description_fr = data.get('description_fr', proto['description_fr']) or None
        steps_fr = data.get('steps_fr', json.loads(proto['steps_fr']) if proto['steps_fr'] else [])
        name_ar = data.get('name_ar', proto['name_ar']) or None
        description_ar = data.get('description_ar', proto['description_ar']) or None
        steps_ar = data.get('steps_ar', json.loads(proto['steps_ar']) if proto['steps_ar'] else [])

        if 'requirements' in data:
            ok_req, parsed_reqs = _validate_protocol_requirements(db, data.get('requirements'))
            if not ok_req:
                return jsonify({'message': parsed_reqs}), 400
        else:
            parsed_reqs = None

        db.execute(
            "UPDATE protocols SET name = ?, description = ?, steps = ?, estimated_duration = ?, "
            "name_fr = ?, description_fr = ?, steps_fr = ?, "
            "name_ar = ?, description_ar = ?, steps_ar = ? WHERE id = ?",
            (name, description, json.dumps(steps), dur_val,
             name_fr, description_fr, json.dumps(steps_fr) if steps_fr else None,
             name_ar, description_ar, json.dumps(steps_ar) if steps_ar else None,
             protocol_id)
        )

        if parsed_reqs is not None:
            db.execute("DELETE FROM protocol_requirements WHERE protocol_id = ?", (protocol_id,))
            for item_id, qty_req in parsed_reqs:
                db.execute(
                    "INSERT INTO protocol_requirements (protocol_id, item_id, quantity_required) VALUES (?, ?, ?)",
                    (protocol_id, item_id, qty_req)
                )
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_PROTOCOL', f"Updated protocol {name}")
        db.commit()
        return jsonify({'message': 'Protocol updated successfully'})

    # DELETE (Soft delete)
    db.execute("UPDATE protocols SET is_active = 0 WHERE id = ?", (protocol_id,))
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_PROTOCOL', f"Deleted protocol {proto['name']}")
    db.commit()
    return jsonify({'message': 'Protocol removed successfully'})

# --- Inventory Management API ---
@app.route('/api/inventory', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor', 'worker'], permission='inventory')
def inventory_list_create():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        rows = db.execute("SELECT * FROM inventory WHERE is_active = 1").fetchall()
        return jsonify([dict(r) for r in rows])

    # POST (Coordinator or Supervisor can create stock templates)
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    data = _get_json_body()
    name = _clean_str(data.get('name'))
    category = _clean_str(data.get('category')).lower()
    stock = _parse_finite_float(data.get('stock', 0.0))
    min_stock = _parse_finite_float(data.get('min_stock', 0.0))
    unit = _clean_str(data.get('unit'))

    if not name or not category or not unit:
        return jsonify({'message': 'Missing required fields'}), 400
    if category not in VALID_INVENTORY_CATEGORIES:
        return jsonify({'message': f'Invalid category. Allowed: {", ".join(VALID_INVENTORY_CATEGORIES)}'}), 400
    if stock is None or stock < 0 or min_stock is None or min_stock < 0:
        return jsonify({'message': 'Stock and min_stock must be non-negative numbers'}), 400

    db.execute(
        "INSERT INTO inventory (name, category, stock, min_stock, unit) VALUES (?, ?, ?, ?, ?)",
        (name, category, stock, min_stock, unit)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_INVENTORY_ITEM', f"Created inventory item {name}")
    db.commit()
    return jsonify({'message': 'Inventory item added successfully'})

@app.route('/api/inventory/<int:item_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'], permission='inventory')
def inventory_update_delete(item_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    item = db.execute("SELECT * FROM inventory WHERE id = ?", (item_id,)).fetchone()
    if not item:
        return jsonify({'message': 'Inventory item not found'}), 404

    if request.method == 'PUT':
        data = _get_json_body()
        name = _clean_str(data.get('name')) if 'name' in data else item['name']
        category = _clean_str(data.get('category')).lower() if 'category' in data else item['category']
        min_stock = _parse_finite_float(data.get('min_stock')) if 'min_stock' in data else item['min_stock']
        unit = _clean_str(data.get('unit')) if 'unit' in data else item['unit']

        if not name or not unit:
            return jsonify({'message': 'Name and unit cannot be empty'}), 400
        if category not in VALID_INVENTORY_CATEGORIES:
            return jsonify({'message': f'Invalid category. Allowed: {", ".join(VALID_INVENTORY_CATEGORIES)}'}), 400
        if min_stock is None or min_stock < 0:
            return jsonify({'message': 'min_stock must be a non-negative number'}), 400

        db.execute(
            "UPDATE inventory SET name = ?, category = ?, min_stock = ?, unit = ? WHERE id = ?",
            (name, category, min_stock, unit, item_id)
        )
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_INVENTORY_ITEM', f"Updated item {name}")
        db.commit()
        return jsonify({'message': 'Inventory item updated successfully'})

    # DELETE (Soft delete)
    db.execute("UPDATE inventory SET is_active = 0 WHERE id = ?", (item_id,))
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_INVENTORY_ITEM', f"Deleted item {item['name']}")
    db.commit()
    return jsonify({'message': 'Inventory item removed successfully'})

def _waha_log_callback(actor_id, actor_username, actor_role, event_label):
    def _cb(phone, ok, detail):
        action = 'WAHA_SENT' if ok else 'WAHA_FAILED'
        log_audit(actor_id, actor_username, actor_role, action, f"[{event_label}] {detail}")
    return _cb


def _resolve_recipient_lang(settings: dict, user_lang: str | None) -> str:
    """Resolve message language for individual users: override when waha_worker_lang != 'auto'."""
    override = (settings.get('waha_worker_lang') or 'auto').strip().lower()
    if override in ('en', 'fr', 'ar'):
        return override
    return user_lang if user_lang in ('en', 'fr', 'ar') else 'en'


def _notify_low_stock_if_needed(db, item_ids):
    """Send WAHA low-stock alerts to coordinators/supervisors and/or WhatsApp Group for items at or below threshold."""
    if not item_ids:
        return
    settings = load_waha_settings(db)
    if settings.get('waha_enabled') != '1':
        return
    send_indiv = settings.get('waha_notify_low_stock') == '1'
    group_id = (settings.get('waha_group_id') or '').strip()
    send_group = bool(group_id) and settings.get('waha_group_low_stock') == '1'
    if not send_indiv and not send_group:
        return

    ph = ','.join('?' * len(item_ids))
    low_items = db.execute(
        f"SELECT name, stock, min_stock, unit FROM inventory WHERE id IN ({ph}) AND is_active = 1 AND stock <= min_stock",
        list(item_ids),
    ).fetchall()
    if not low_items:
        return

    tpl = settings.get('waha_tpl_low_stock', '')
    group_lang = settings.get('waha_group_lang') or 'en'
    messages = []
    if send_indiv:
        recipients = db.execute(
            "SELECT phone, language FROM users WHERE role IN ('coordinator', 'supervisor') AND is_active = 1 AND phone IS NOT NULL AND phone != ''"
        ).fetchall()
        for item in low_items:
            for r in recipients:
                lang = _resolve_recipient_lang(settings, r['language'])
                msg = build_low_stock_msg(lang, item['name'], item['stock'], item['min_stock'], item['unit'], custom_template=tpl)
                messages.append((r['phone'], msg))
    if send_group:
        for item in low_items:
            msg = build_low_stock_msg(group_lang, item['name'], item['stock'], item['min_stock'], item['unit'], custom_template=tpl)
            messages.append((group_id, msg))
    if messages:
        dispatch_whatsapp_messages(settings, messages, on_result=_waha_log_callback(None, 'system', 'system', 'LOW_STOCK'))


def _notify_task_assignment(db, current_user, task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=False, photo_path=None):
    """Send WAHA WhatsApp assignment notifications to the assigned executor, supervisor, and/or WhatsApp Group."""
    settings = load_waha_settings(db)
    if settings.get('waha_enabled') != '1':
        return
    send_indiv = settings.get('waha_notify_assigned') == '1'
    group_id = (settings.get('waha_group_id') or '').strip()
    send_group = bool(group_id) and settings.get('waha_group_assigned') == '1'
    if not send_indiv and not send_group:
        return

    proto_row = db.execute("SELECT name, name_fr, name_ar FROM protocols WHERE id = ?", (protocol_id,)).fetchone()
    node_row = db.execute("SELECT name FROM facility_nodes WHERE id = ?", (node_id,)).fetchone()
    worker_row = db.execute("SELECT name, phone, language FROM users WHERE id = ?", (worker_id,)).fetchone()
    sup_row = db.execute("SELECT name, phone, language FROM users WHERE id = ?", (supervisor_id,)).fetchone()

    n_name = node_row['name'] if node_row else f'Node #{node_id}'
    w_name = worker_row['name'] if worker_row else f'User #{worker_id}'
    s_name = sup_row['name'] if sup_row else current_user['name']
    tpl = settings.get('waha_tpl_assigned', '')

    def _proto_for(lang):
        if not proto_row:
            return f'Protocol #{protocol_id}'
        if lang == 'fr' and proto_row['name_fr']:
            return proto_row['name_fr']
        if lang == 'ar' and proto_row['name_ar']:
            return proto_row['name_ar']
        return proto_row['name']

    messages = []
    if send_indiv:
        if worker_row and worker_row['phone']:
            lang = _resolve_recipient_lang(settings, worker_row['language'])
            msg = build_task_assigned_msg(lang, task_id, _proto_for(lang), n_name, s_name, worker_name=w_name, custom_template=tpl)
            messages.append((worker_row['phone'], msg, photo_path))
        else:
            log_audit(current_user['id'], current_user['username'], current_user['role'], 'WAHA_SKIPPED',
                      f"[TASK_ASSIGNED #{task_id}] Assignee {w_name} has no WhatsApp phone number configured")
            db.commit()

        if notify_supervisor and sup_row and str(supervisor_id) != str(worker_id) and str(supervisor_id) != str(current_user['id']):
            if sup_row['phone']:
                lang = _resolve_recipient_lang(settings, sup_row['language'])
                msg = build_task_assigned_msg(lang, task_id, _proto_for(lang), n_name, s_name, worker_name=w_name, custom_template=tpl)
                messages.append((sup_row['phone'], msg, photo_path))

    if send_group:
        glang = settings.get('waha_group_lang') or 'en'
        gmsg = build_task_assigned_msg(glang, task_id, _proto_for(glang), n_name, s_name, worker_name=w_name, custom_template=tpl)
        messages.append((group_id, gmsg, photo_path))

    if messages:
        dispatch_whatsapp_messages(
            settings,
            messages,
            on_result=_waha_log_callback(current_user['id'], current_user['username'], current_user['role'], f'TASK_ASSIGNED #{task_id}')
        )


@app.route('/api/inventory/<int:item_id>/adjust', methods=['POST'])
@login_required(['coordinator', 'supervisor'], permission='inventory')
def inventory_adjust_stock(item_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    item = db.execute("SELECT * FROM inventory WHERE id = ? AND is_active = 1", (item_id,)).fetchone()
    if not item:
        return jsonify({'message': 'Inventory item not found'}), 404

    data = _get_json_body()
    quantity = data.get('quantity')
    notes = _clean_str(data.get('notes'))

    qty = _parse_finite_float(quantity)
    if qty is None or qty == 0:
        return jsonify({'message': 'Quantity must be a non-zero finite number'}), 400
    if item['stock'] + qty < 0:
        return jsonify({'message': f"Insufficient stock. Current stock is {item['stock']} {item['unit']}."}), 400

    db.execute("UPDATE inventory SET stock = stock + ? WHERE id = ?", (qty, item_id))
    db.execute(
        "INSERT INTO inventory_logs (item_id, quantity, user_id, notes) VALUES (?, ?, ?, ?)",
        (item_id, qty, current_user['id'], notes or 'Manual adjustment')
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'ADJUST_STOCK', f"Adjusted {item['name']} by {qty}")
    db.commit()
    if qty < 0:
        _notify_low_stock_if_needed(db, [item_id])
    return jsonify({'message': 'Stock adjusted successfully'})

@app.route('/api/inventory/logs', methods=['GET'])
@login_required(['coordinator', 'supervisor'], permission='inventory')
def inventory_logs():
    db = get_db()
    item_id = request.args.get('item_id')
    limit = _parse_limit(request.args.get('limit'), default=500, max_val=2000)
    if item_id:
        rows = db.execute(
            "SELECT il.*, i.name as item_name, i.unit, u.name as user_name "
            "FROM inventory_logs il "
            "JOIN inventory i ON il.item_id = i.id "
            "LEFT JOIN users u ON il.user_id = u.id "
            "WHERE il.item_id = ? "
            "ORDER BY il.created_at DESC LIMIT ?", (item_id, limit)
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT il.*, i.name as item_name, i.unit, u.name as user_name "
            "FROM inventory_logs il "
            "JOIN inventory i ON il.item_id = i.id "
            "LEFT JOIN users u ON il.user_id = u.id "
            "ORDER BY il.created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return jsonify([dict(r) for r in rows])

# --- Tasks Workflow API ---
@app.route('/api/tasks', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor', 'worker', 'validator'], permission='tasks')
def tasks_list_create():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        limit = _parse_limit(request.args.get('limit'), default=500, max_val=2000)
        proto_cols = (
            "p.name as protocol_name, p.steps as protocol_steps, p.description as protocol_description, "
            "p.name_fr as protocol_name_fr, p.description_fr as protocol_description_fr, p.steps_fr as protocol_steps_fr, "
            "p.name_ar as protocol_name_ar, p.description_ar as protocol_description_ar, p.steps_ar as protocol_steps_ar, "
            "p.estimated_duration as protocol_duration"
        )
        if current_user['role'] == 'worker':
            query = f"SELECT t.*, {proto_cols}, fn.name as node_name " \
                    "FROM tasks t JOIN protocols p ON t.protocol_id = p.id JOIN facility_nodes fn ON t.node_id = fn.id " \
                    "WHERE t.worker_id = ? ORDER BY t.id DESC LIMIT ?"
            rows = db.execute(query, (current_user['id'], limit)).fetchall()
        elif current_user['role'] == 'validator':
            query = f"SELECT t.*, {proto_cols}, fn.name as node_name, w.name as worker_name, s.name as supervisor_name " \
                    "FROM tasks t JOIN protocols p ON t.protocol_id = p.id JOIN facility_nodes fn ON t.node_id = fn.id " \
                    "JOIN users w ON t.worker_id = w.id JOIN users s ON t.supervisor_id = s.id " \
                    "WHERE t.status = 'pending_validation' ORDER BY t.id DESC LIMIT ?"
            rows = db.execute(query, (limit,)).fetchall()
        else:
            query = f"SELECT t.*, {proto_cols}, fn.name as node_name, w.name as worker_name, s.name as supervisor_name " \
                    "FROM tasks t JOIN protocols p ON t.protocol_id = p.id JOIN facility_nodes fn ON t.node_id = fn.id " \
                    "JOIN users w ON t.worker_id = w.id JOIN users s ON t.supervisor_id = s.id " \
                    "ORDER BY t.id DESC LIMIT ?"
            rows = db.execute(query, (limit,)).fetchall()

        task_ids = [r['id'] for r in rows]
        proto_ids = list({r['protocol_id'] for r in rows})

        cons_by_task = {}
        if task_ids:
            ph = ','.join('?' * len(task_ids))
            for c in db.execute(
                f"SELECT tc.task_id, tc.quantity_used, i.name as item_name, i.unit "
                f"FROM task_consumptions tc JOIN inventory i ON tc.item_id = i.id "
                f"WHERE tc.task_id IN ({ph})", task_ids
            ).fetchall():
                cons_by_task.setdefault(c['task_id'], []).append({
                    'quantity_used': c['quantity_used'],
                    'item_name': c['item_name'],
                    'unit': c['unit'],
                })

        reqs_by_proto = {}
        if proto_ids:
            ph = ','.join('?' * len(proto_ids))
            for req in db.execute(
                f"SELECT pr.protocol_id, pr.quantity_required, i.name as item_name, i.unit "
                f"FROM protocol_requirements pr JOIN inventory i ON pr.item_id = i.id "
                f"WHERE pr.protocol_id IN ({ph})", proto_ids
            ).fetchall():
                reqs_by_proto.setdefault(req['protocol_id'], []).append({
                    'quantity_required': req['quantity_required'],
                    'item_name': req['item_name'],
                    'unit': req['unit'],
                })

        result = []
        for r in rows:
            t_dict = dict(r)
            for skey in ('protocol_steps', 'protocol_steps_fr', 'protocol_steps_ar'):
                raw = t_dict.get(skey)
                if raw and isinstance(raw, str):
                    try:
                        t_dict[skey] = json.loads(raw)
                    except Exception:
                        t_dict[skey] = []
                elif not raw:
                    t_dict[skey] = []
            t_dict['consumptions'] = cons_by_task.get(t_dict['id'], [])
            t_dict['protocol_requirements'] = reqs_by_proto.get(t_dict['protocol_id'], [])
            result.append(t_dict)

        return jsonify(result)
        
    # POST (Supervisor or Coordinator only)
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    data = _get_json_body()
    protocol_id = data.get('protocol_id')
    worker_id = data.get('worker_id')
    supervisor_id = data.get('supervisor_id') or current_user['id']
    if current_user['role'] != 'coordinator':
        # Non-coordinator supervisors cannot forge another supervisor_id
        supervisor_id = current_user['id']
    node_id = data.get('node_id')
    photo_location_b64 = data.get('photo_location')

    if not protocol_id or not worker_id or not node_id:
        return jsonify({'message': 'Missing protocol, worker, or facility node'}), 400

    if not db.execute("SELECT id FROM protocols WHERE id = ? AND is_active = 1", (protocol_id,)).fetchone():
        return jsonify({'message': 'Protocol not found or inactive'}), 400
    if not db.execute("SELECT id FROM facility_nodes WHERE id = ? AND is_active = 1", (node_id,)).fetchone():
        return jsonify({'message': 'Facility node not found or inactive'}), 400
    if not db.execute("SELECT id FROM users WHERE id = ? AND is_active = 1 AND is_approved = 1", (worker_id,)).fetchone():
        return jsonify({'message': 'Assigned worker not found or inactive'}), 400
    if not db.execute("SELECT id FROM users WHERE id = ? AND is_active = 1 AND is_approved = 1 AND role IN ('coordinator', 'supervisor')", (supervisor_id,)).fetchone():
        return jsonify({'message': 'Assigned supervisor not found or invalid role'}), 400

    fn_location = None
    if photo_location_b64:
        fn_location = save_base64_image(photo_location_b64, 'location')
        if not fn_location:
            return jsonify({'message': 'Invalid or oversized location photo'}), 400

    cursor = db.execute(
        "INSERT INTO tasks (protocol_id, worker_id, supervisor_id, node_id, status, photo_location) VALUES (?, ?, ?, ?, 'assigned', ?)",
        (protocol_id, worker_id, supervisor_id, node_id, fn_location)
    )
    new_task_id = cursor.lastrowid
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_TASK', f"Assigned protocol {protocol_id} on node {node_id} to user {worker_id} (supervisor {supervisor_id})")
    db.commit()

    _notify_task_assignment(db, current_user, new_task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=True, photo_path=fn_location)

    return jsonify({'message': 'Task created and assigned successfully'})


@app.route('/api/tasks/<int:task_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'], permission='tasks')
def task_edit_delete(task_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor']:
        return jsonify({'message': 'Forbidden'}), 403

    # Check if task exists
    task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404

    if task['status'] == 'completed':
        return jsonify({'message': 'Completed tasks cannot be edited or deleted'}), 400

    if request.method == 'DELETE':
        db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_TASK', f"Deleted task {task_id}")
        db.commit()
        return jsonify({'message': 'Task deleted successfully'})

    # PUT
    data = _get_json_body()
    protocol_id = data.get('protocol_id')
    worker_id = data.get('worker_id')
    supervisor_id = data.get('supervisor_id') or task['supervisor_id']
    if current_user['role'] != 'coordinator':
        supervisor_id = task['supervisor_id']
    node_id = data.get('node_id')
    status = data.get('status')
    photo_location = data.get('photo_location')

    if not protocol_id or not worker_id or not node_id:
        return jsonify({'message': 'Missing protocol, worker, or facility node'}), 400

    if not db.execute("SELECT id FROM protocols WHERE id = ? AND is_active = 1", (protocol_id,)).fetchone():
        return jsonify({'message': 'Protocol not found or inactive'}), 400
    if not db.execute("SELECT id FROM facility_nodes WHERE id = ? AND is_active = 1", (node_id,)).fetchone():
        return jsonify({'message': 'Facility node not found or inactive'}), 400
    if not db.execute("SELECT id FROM users WHERE id = ? AND is_active = 1 AND is_approved = 1", (worker_id,)).fetchone():
        return jsonify({'message': 'Assigned worker not found or inactive'}), 400
    if not db.execute("SELECT id FROM users WHERE id = ? AND is_active = 1 AND is_approved = 1 AND role IN ('coordinator', 'supervisor')", (supervisor_id,)).fetchone():
        return jsonify({'message': 'Assigned supervisor not found or invalid role'}), 400

    final_status = task['status']
    if status is not None:
        clean_status = _clean_str(status)
        if clean_status not in VALID_TASK_STATUSES:
            return jsonify({'message': f'Invalid task status. Allowed: {", ".join(VALID_TASK_STATUSES)}'}), 400
        if clean_status == 'completed':
            return jsonify({'message': 'Tasks cannot be marked completed directly via edit; use the validation endpoint'}), 400
        final_status = clean_status

    final_notes = data['notes'] if 'notes' in data else task['notes']

    final_photo_location = task['photo_location']
    if photo_location:
        if isinstance(photo_location, str) and (photo_location.startswith('data:image') or ',' in photo_location or len(photo_location) > 200):
            fn = save_base64_image(photo_location, 'location')
            if not fn:
                return jsonify({'message': 'Invalid or oversized location photo'}), 400
            final_photo_location = fn
        elif photo_location == task['photo_location']:
            final_photo_location = task['photo_location']
        else:
            return jsonify({'message': 'Invalid photo_location value'}), 400
    elif 'photo_location' in data and data['photo_location'] is None:
        final_photo_location = None

    assignee_changed = str(worker_id) != str(task['worker_id'])
    supervisor_changed = str(supervisor_id) != str(task['supervisor_id'])

    db.execute(
        "UPDATE tasks SET protocol_id = ?, worker_id = ?, supervisor_id = ?, node_id = ?, status = ?, notes = ?, photo_location = ? WHERE id = ?",
        (protocol_id, worker_id, supervisor_id, node_id, final_status, final_notes, final_photo_location, task_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'EDIT_TASK', f"Edited task {task_id}")
    db.commit()

    if assignee_changed or supervisor_changed:
        _notify_task_assignment(db, current_user, task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=supervisor_changed, photo_path=final_photo_location)

    return jsonify({'message': 'Task updated successfully'})

@app.route('/api/tasks/<int:task_id>/status', methods=['POST'])
@login_required(['worker', 'supervisor', 'coordinator'], permission='tasks')
def task_status_update(task_id):
    db = get_db()
    current_user = get_current_user()

    data = _get_json_body()
    status = _clean_str(data.get('status'))

    task = db.execute("SELECT * FROM tasks WHERE id = ? AND worker_id = ?", (task_id, current_user['id'])).fetchone()
    if not task:
        return jsonify({'message': 'Task not found or unauthorized'}), 404

    now = datetime.datetime.now().isoformat()

    if status == 'accepted' and task['status'] in ['assigned', 'rejected']:
        db.execute("UPDATE tasks SET status = 'accepted', rejection_reason = NULL, end_time = NULL WHERE id = ?", (task_id,))
    elif status == 'in_progress' and task['status'] == 'accepted':
        photo_before_b64 = data.get('photo_before')
        final_before = task['photo_before']
        if photo_before_b64:
            fn_before = save_base64_image(photo_before_b64, 'before')
            if not fn_before:
                return jsonify({'message': 'Invalid or oversized before photo'}), 400
            final_before = fn_before
        db.execute("UPDATE tasks SET status = 'in_progress', start_time = ?, photo_before = ? WHERE id = ?", (now, final_before, task_id))
    elif status == 'accepted' and task['status'] == 'in_progress':
        db.execute("UPDATE tasks SET status = 'accepted' WHERE id = ?", (task_id,))
    else:
        return jsonify({'message': 'Invalid status transition'}), 400

    log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_TASK_STATUS', f"Task #{task_id} status updated to {status}")
    db.commit()
    return jsonify({'message': f'Task status updated to {status}'})

# save_base64_image is now imported from utils.image_utils (with security validation)

@app.route('/api/tasks/<int:task_id>/submit', methods=['POST'])
@login_required(['worker', 'supervisor', 'coordinator'], permission='tasks')
def task_submit(task_id):
    db = get_db()
    current_user = get_current_user()

    task = db.execute("SELECT * FROM tasks WHERE id = ? AND worker_id = ?", (task_id, current_user['id'])).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404

    if task['status'] != 'in_progress':
        return jsonify({'message': f"Task must be in_progress to submit (current status: {task['status']})"}), 400

    data = _get_json_body()
    notes = data.get('notes')
    consumptions = data.get('consumptions', [])
    photo_before_b64 = data.get('photo_before')
    photo_after_b64 = data.get('photo_after')

    if not isinstance(consumptions, list):
        return jsonify({'message': 'Consumptions must be a list'}), 400

    # Validate all consumptions before mutating inventory or saving files
    parsed_consumptions = []
    totals_by_item = {}
    for c in consumptions:
        if not isinstance(c, dict) or 'item_id' not in c or 'quantity' not in c:
            return jsonify({'message': 'Each consumption entry must include item_id and quantity'}), 400
        qty_used = _parse_finite_float(c.get('quantity'))
        if qty_used is None or qty_used <= 0:
            return jsonify({'message': 'Consumption quantity must be a positive finite number'}), 400
        item_id = c['item_id']
        item_row = db.execute("SELECT id, name, stock, unit FROM inventory WHERE id = ? AND is_active = 1", (item_id,)).fetchone()
        if not item_row:
            return jsonify({'message': f'Inventory item #{item_id} not found or inactive'}), 400
        totals_by_item[item_row['id']] = totals_by_item.get(item_row['id'], 0.0) + qty_used
        parsed_consumptions.append((item_row['id'], qty_used))

    for item_id, total_qty in totals_by_item.items():
        item_row = db.execute("SELECT name, stock, unit FROM inventory WHERE id = ?", (item_id,)).fetchone()
        if item_row['stock'] < total_qty:
            return jsonify({'message': f"Insufficient stock for {item_row['name']} (available: {item_row['stock']} {item_row['unit']})"}), 400

    final_before = task['photo_before']
    if photo_before_b64:
        fn_before = save_base64_image(photo_before_b64, 'before')
        if not fn_before:
            return jsonify({'message': 'Invalid or oversized before photo'}), 400
        final_before = fn_before

    final_after = task['photo_after']
    if photo_after_b64:
        fn_after = save_base64_image(photo_after_b64, 'after')
        if not fn_after:
            return jsonify({'message': 'Invalid or oversized after photo'}), 400
        final_after = fn_after

    now = datetime.datetime.now().isoformat()

    db.execute("DELETE FROM task_consumptions WHERE task_id = ?", (task_id,))

    for item_id, qty_used in parsed_consumptions:
        db.execute("UPDATE inventory SET stock = stock - ? WHERE id = ?", (qty_used, item_id))
        db.execute(
            "INSERT INTO task_consumptions (task_id, item_id, quantity_used) VALUES (?, ?, ?)",
            (task_id, item_id, qty_used)
        )
        db.execute(
            "INSERT INTO inventory_logs (item_id, task_id, quantity, user_id, notes) VALUES (?, ?, ?, ?, ?)",
            (item_id, task_id, -qty_used, current_user['id'], f"Consumed in task #{task_id}")
        )

    db.execute(
        "UPDATE tasks SET status = 'pending_validation', notes = ?, end_time = ?, photo_before = ?, photo_after = ? WHERE id = ?",
        (notes, now, final_before, final_after, task_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'SUBMIT_TASK', f"Task #{task_id} completed and submitted for validation")
    db.commit()

    # WAHA notifications: Task submitted for validation + Low stock alerts
    settings = load_waha_settings(db)
    send_indiv_sub = settings.get('waha_enabled') == '1' and settings.get('waha_notify_submitted') == '1'
    group_id = (settings.get('waha_group_id') or '').strip()
    send_group_sub = settings.get('waha_enabled') == '1' and bool(group_id) and settings.get('waha_group_submitted') == '1'
    if send_indiv_sub or send_group_sub:
        proto_row = db.execute("SELECT name, name_fr, name_ar FROM protocols WHERE id = ?", (task['protocol_id'],)).fetchone()
        node_row = db.execute("SELECT name FROM facility_nodes WHERE id = ?", (task['node_id'],)).fetchone()
        sup_row = db.execute("SELECT name FROM users WHERE id = ?", (task['supervisor_id'],)).fetchone()
        n_name = node_row['name'] if node_row else f"Node #{task['node_id']}"
        s_name = sup_row['name'] if sup_row else ''
        tpl = settings.get('waha_tpl_submitted', '')

        def _proto_sub(lang):
            if not proto_row:
                return f"Protocol #{task['protocol_id']}"
            if lang == 'fr' and proto_row['name_fr']:
                return proto_row['name_fr']
            if lang == 'ar' and proto_row['name_ar']:
                return proto_row['name_ar']
            return proto_row['name']

        sub_photo = final_after or final_before or task['photo_location']
        messages = []
        if send_indiv_sub:
            recipients = db.execute(
                "SELECT DISTINCT phone, language FROM users "
                "WHERE is_active = 1 AND phone IS NOT NULL AND phone != '' "
                "AND (role = 'validator' OR id = ?)",
                (task['supervisor_id'],)
            ).fetchall()
            for r in recipients:
                lang = _resolve_recipient_lang(settings, r['language'])
                messages.append((r['phone'], build_task_submitted_msg(lang, task_id, _proto_sub(lang), n_name, current_user['name'], supervisor_name=s_name, custom_template=tpl), sub_photo))
        if send_group_sub:
            glang = settings.get('waha_group_lang') or 'en'
            messages.append((group_id, build_task_submitted_msg(glang, task_id, _proto_sub(glang), n_name, current_user['name'], supervisor_name=s_name, custom_template=tpl), sub_photo))
        if messages:
            dispatch_whatsapp_messages(
                settings,
                messages,
                on_result=_waha_log_callback(current_user['id'], current_user['username'], current_user['role'], f'TASK_SUBMITTED #{task_id}')
            )

    consumed_ids = [item_id for item_id, _ in parsed_consumptions]
    _notify_low_stock_if_needed(db, consumed_ids)

    return jsonify({'message': 'Task submitted for validation successfully'})

@app.route('/api/tasks/<int:task_id>/validate', methods=['POST'])
@login_required(['coordinator', 'supervisor', 'validator'], permission='tasks')
def task_validate(task_id):
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor', 'validator']:
        return jsonify({'message': 'Forbidden'}), 403

    task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404

    if task['status'] != 'pending_validation':
        return jsonify({'message': f"Task must be pending_validation to validate (current status: {task['status']})"}), 400

    if task['worker_id'] == current_user['id'] and current_user['role'] != 'coordinator':
        return jsonify({'message': 'You cannot validate a task assigned to yourself'}), 403

    data = _get_json_body()
    approved = data.get('approved')
    if not isinstance(approved, bool):
        return jsonify({'message': 'Field "approved" must be a boolean (true or false)'}), 400
    rejection_reason = _clean_str(data.get('rejection_reason'))

    if approved:
        db.execute("UPDATE tasks SET status = 'completed', rejection_reason = NULL WHERE id = ?", (task_id,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'VALIDATE_TASK_APPROVE', f"Task #{task_id} approved by validation")
        db.commit()
    else:
        if not rejection_reason:
            return jsonify({'message': 'Rejection reason is required'}), 400

        db.execute("UPDATE tasks SET status = 'rejected', rejection_reason = ? WHERE id = ?", (rejection_reason, task_id))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'VALIDATE_TASK_REJECT', f"Task #{task_id} rejected. Reason: {rejection_reason}")
        db.commit()

    # WAHA notification: Task approved or rejected -> worker and/or WhatsApp Group
    settings = load_waha_settings(db)
    send_indiv_val = settings.get('waha_enabled') == '1' and settings.get('waha_notify_validated') == '1'
    group_id = (settings.get('waha_group_id') or '').strip()
    send_group_val = settings.get('waha_enabled') == '1' and bool(group_id) and settings.get('waha_group_validated') == '1'
    if send_indiv_val or send_group_val:
        worker_row = db.execute("SELECT name, phone, language FROM users WHERE id = ?", (task['worker_id'],)).fetchone()
        proto_row = db.execute("SELECT name, name_fr, name_ar FROM protocols WHERE id = ?", (task['protocol_id'],)).fetchone()
        node_row = db.execute("SELECT name FROM facility_nodes WHERE id = ?", (task['node_id'],)).fetchone()
        n_name = node_row['name'] if node_row else f"Node #{task['node_id']}"
        w_name = worker_row['name'] if worker_row else f"User #{task['worker_id']}"

        def _proto_val(lang):
            if not proto_row:
                return f"Protocol #{task['protocol_id']}"
            if lang == 'fr' and proto_row['name_fr']:
                return proto_row['name_fr']
            if lang == 'ar' and proto_row['name_ar']:
                return proto_row['name_ar']
            return proto_row['name']

        val_photo = task['photo_after'] or task['photo_before'] or task['photo_location']
        messages = []
        if send_indiv_val and worker_row and worker_row['phone']:
            lang = _resolve_recipient_lang(settings, worker_row['language'])
            msg = build_task_validated_msg(
                lang, task_id, _proto_val(lang), n_name, bool(approved), rejection_reason,
                worker_name=w_name,
                custom_approved_template=settings.get('waha_tpl_validated_approved', ''),
                custom_rejected_template=settings.get('waha_tpl_validated_rejected', ''),
            )
            messages.append((worker_row['phone'], msg, val_photo))
        if send_group_val:
            glang = settings.get('waha_group_lang') or 'en'
            gmsg = build_task_validated_msg(
                glang, task_id, _proto_val(glang), n_name, bool(approved), rejection_reason,
                worker_name=w_name,
                custom_approved_template=settings.get('waha_tpl_validated_approved', ''),
                custom_rejected_template=settings.get('waha_tpl_validated_rejected', ''),
            )
            messages.append((group_id, gmsg, val_photo))
        if messages:
            dispatch_whatsapp_messages(
                settings,
                messages,
                on_result=_waha_log_callback(current_user['id'], current_user['username'], current_user['role'], f'TASK_VALIDATED #{task_id}')
            )

    return jsonify({'message': 'Task approved successfully' if approved else 'Task rejected and returned to worker'})

# --- Reports & Analytics API ---
@app.route('/api/reports', methods=['GET'])
@login_required(['coordinator', 'supervisor'], permission='reports')
def reports_data():
    db = get_db()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    return jsonify(compute_report_metrics(db, start_date, end_date))

# --- Audit API ---
@app.route('/api/audit', methods=['GET'])
@login_required(['coordinator'], permission='audit')
def audit_logs():
    db = get_db()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    username = request.args.get('username')
    
    query = "SELECT * FROM audit_logs WHERE 1=1"
    params = []
    
    if start_date:
        query += " AND date(created_at) >= ?"
        params.append(start_date)
    if end_date:
        query += " AND date(created_at) <= ?"
        params.append(end_date)
    if username:
        query += " AND username = ?"
        params.append(username)
        
    query += " ORDER BY created_at DESC LIMIT 500"
    
    rows = db.execute(query, params).fetchall()
    return jsonify([dict(r) for r in rows])

@app.route('/api/audit/export', methods=['GET'])
@login_required(['coordinator'], permission='audit')
def export_audit_logs():
    import openpyxl
    db = get_db()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    username = request.args.get('username')

    query = "SELECT * FROM audit_logs WHERE 1=1"
    params = []
    if start_date:
        query += " AND date(created_at) >= ?"
        params.append(start_date)
    if end_date:
        query += " AND date(created_at) <= ?"
        params.append(end_date)
    if username:
        query += " AND username = ?"
        params.append(username)
    query += " ORDER BY created_at DESC"

    rows = db.execute(query, params).fetchall()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Audit Trail"
    headers = ["Timestamp", "Actor", "Role", "Action Code", "Details"]
    ws.append(headers)
    for r in rows:
        ws.append(sanitize_excel_row([
            r['created_at'], r['username'], (r['role'] or '').capitalize(), r['action'], r['details']
        ]))
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Audit_Trail_{timestamp}.xlsx")

@app.route('/api/reports/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'], permission='reports')
def export_reports_excel():
    import openpyxl
    from openpyxl.styles import Font, Alignment

    db = get_db()
    metrics_data = compute_report_metrics(db, request.args.get('start_date'), request.args.get('end_date'))

    wb = openpyxl.Workbook()
    title_font = Font(name="Calibri", size=16, bold=True, color="1F2937")
    section_font = Font(name="Calibri", size=13, bold=True, color="1F2937")
    bold_font = Font(name="Calibri", size=11, bold=True)

    ws_ov = wb.active
    ws_ov.title = "Overview"
    ws_ov.views.sheetView[0].showGridLines = True
    ws_ov.append([])
    ws_ov.append(["Sanitation System Analytics Report"])
    ws_ov.cell(row=2, column=1).font = title_font
    ws_ov.append([f"Generated at: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"])
    ws_ov.cell(row=3, column=1).font = Font(italic=True, size=10)
    ws_ov.append([])
    ws_ov.append(["Key Metrics"])
    ws_ov.cell(row=5, column=1).font = section_font

    for m_label, m_val in [
        ("Average Task Completion Time", f"{metrics_data['avg_task_duration']} mins"),
        ("Validation Quality Approval Rate", f"{metrics_data['validation_rate']}%"),
        ("Active Low Stock Alerts Count", f"{metrics_data['low_stock_alerts']} products"),
    ]:
        ws_ov.append([m_label, m_val])
        curr_row = ws_ov.max_row
        ws_ov.cell(row=curr_row, column=1).font = NORMAL_FONT
        ws_ov.cell(row=curr_row, column=2).font = bold_font
        ws_ov.cell(row=curr_row, column=1).border = THIN_BORDER
        ws_ov.cell(row=curr_row, column=2).border = THIN_BORDER

    ws_ov.append([])
    ws_ov.append(["Tasks Breakdown by Status"])
    ws_ov.cell(row=10, column=1).font = section_font
    ws_ov.append(["Status", "Count"])
    for col_idx in (1, 2):
        cell = ws_ov.cell(row=11, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="left")

    for status_name, count_val in metrics_data['status_counts'].items():
        ws_ov.append([status_name.replace('_', ' ').capitalize(), count_val])
        curr_row = ws_ov.max_row
        for col_idx in (1, 2):
            ws_ov.cell(row=curr_row, column=col_idx).font = NORMAL_FONT
            ws_ov.cell(row=curr_row, column=col_idx).border = THIN_BORDER
    autofit_columns(ws_ov, min_width=15)

    for title, headers, rows_iter in [
        ("Worker Performance", ["Worker Name", "Average Time (mins)", "Tasks Completed"],
         ([wp['name'], wp['avg_time'], wp['tasks_completed']] for wp in metrics_data['worker_performance'])),
        ("Machine Performance", ["Machine/Area", "Average Time (mins)", "Tasks Completed"],
         ([mp['name'], mp['avg_time'], mp['tasks_completed']] for mp in metrics_data['machine_performance'])),
        ("Supervisor Activity", ["Supervisor Name", "Tasks Created/Assigned"],
         ([sp['name'], sp['tasks_assigned']] for sp in metrics_data['supervisor_performance'])),
    ]:
        ws = wb.create_sheet(title=title)
        ws.append(headers)
        for row_vals in rows_iter:
            ws.append(sanitize_excel_row(row_vals))
        style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Sanitation_Report_{timestamp}.xlsx")

@app.route('/api/inventory/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'], permission='inventory')
def export_inventory_catalog():
    import openpyxl
    db = get_db()
    inv_rows = db.execute("SELECT * FROM inventory WHERE is_active = 1").fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Inventory Catalog"
    headers = ["Product Name", "Category", "Current Stock", "Alert Threshold", "Unit", "Status"]
    ws.append(headers)
    for i in inv_rows:
        is_low = i['stock'] <= i['min_stock']
        ws.append(sanitize_excel_row([
            i['name'], (i['category'] or '').capitalize(), i['stock'], i['min_stock'], i['unit'],
            "LOW STOCK ALERT" if is_low else "Optimal"
        ]))
        if is_low:
            ws.cell(row=ws.max_row, column=6).font = ALERT_FONT
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Inventory_Catalog_{timestamp}.xlsx")

@app.route('/api/inventory/logs/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'], permission='inventory')
def export_consumption_logs():
    import openpyxl
    db = get_db()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    username = request.args.get('username')

    query = (
        "SELECT il.*, i.name as item_name, i.unit, u.username as user_name "
        "FROM inventory_logs il "
        "JOIN inventory i ON il.item_id = i.id "
        "LEFT JOIN users u ON il.user_id = u.id "
        "WHERE il.quantity < 0"
    )
    params = []
    if start_date:
        query += " AND date(il.created_at) >= ?"
        params.append(start_date)
    if end_date:
        query += " AND date(il.created_at) <= ?"
        params.append(end_date)
    if username:
        query += " AND u.username = ?"
        params.append(username)
    query += " ORDER BY il.created_at DESC"

    rows = db.execute(query, params).fetchall()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Consumption Logs"
    headers = ["Timestamp", "Product Name", "Quantity Consumed", "Unit", "Task ID", "Logged By", "Notes"]
    ws.append(headers)
    for r in rows:
        ws.append(sanitize_excel_row([
            r['created_at'], r['item_name'], abs(r['quantity']), r['unit'], r['task_id'], r['user_name'] or 'System', r['notes']
        ]))
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Consumption_Logs_{timestamp}.xlsx")

@app.route('/api/tasks/export', methods=['GET'])
@login_required(['coordinator', 'supervisor', 'validator'], permission='tasks')
def export_tasks_excel():
    import openpyxl
    db = get_db()
    current_user = get_current_user()
    if current_user['role'] not in ['coordinator', 'supervisor', 'validator']:
        return jsonify({'message': 'Forbidden'}), 403
    if current_user['role'] == 'validator':
        rows = db.execute("""
            SELECT t.*, p.name as protocol_name, w.name as worker_name, s.name as supervisor_name, fn.name as node_name
            FROM tasks t
            JOIN protocols p ON t.protocol_id = p.id
            JOIN users w ON t.worker_id = w.id
            JOIN users s ON t.supervisor_id = s.id
            JOIN facility_nodes fn ON t.node_id = fn.id
            WHERE t.status = 'pending_validation'
            ORDER BY t.id DESC
        """).fetchall()
    else:
        rows = db.execute("""
            SELECT t.*, p.name as protocol_name, w.name as worker_name, s.name as supervisor_name, fn.name as node_name
            FROM tasks t
            JOIN protocols p ON t.protocol_id = p.id
            JOIN users w ON t.worker_id = w.id
            JOIN users s ON t.supervisor_id = s.id
            JOIN facility_nodes fn ON t.node_id = fn.id
            ORDER BY t.id DESC
        """).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sanitation Tasks"
    headers = ["Task ID", "Protocol", "Area/Machine", "Worker", "Supervisor", "Status", "Start Time", "End Time", "Notes", "Rejection Reason"]
    ws.append(headers)
    for r in rows:
        ws.append(sanitize_excel_row([
            r['id'], r['protocol_name'], r['node_name'], r['worker_name'],
            r['supervisor_name'], r['status'], r['start_time'] or '',
            r['end_time'] or '', r['notes'] or '', r['rejection_reason'] or ''
        ]))
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'EXPORT_TASKS', 'Exported sanitation tasks to Excel')
    db.commit()
    return send_workbook(wb, f"Sanitation_Tasks_{timestamp}.xlsx")


def _serialize_waha_settings(s: dict) -> dict:
    return {
        'waha_enabled': s['waha_enabled'] == '1',
        'waha_url': s['waha_url'],
        'waha_session': s['waha_session'],
        'waha_default_country_code': s.get('waha_default_country_code', '212'),
        'has_api_key': bool(s['waha_api_key']),
        'waha_notify_assigned': s['waha_notify_assigned'] == '1',
        'waha_notify_submitted': s['waha_notify_submitted'] == '1',
        'waha_notify_validated': s['waha_notify_validated'] == '1',
        'waha_notify_low_stock': s['waha_notify_low_stock'] == '1',
        'waha_worker_lang': s.get('waha_worker_lang', 'auto'),
        'waha_send_images': s.get('waha_send_images', '1') == '1',
        'waha_group_id': s.get('waha_group_id', ''),
        'waha_group_lang': s.get('waha_group_lang', 'en'),
        'waha_group_assigned': s.get('waha_group_assigned', '0') == '1',
        'waha_group_submitted': s.get('waha_group_submitted', '0') == '1',
        'waha_group_validated': s.get('waha_group_validated', '0') == '1',
        'waha_group_low_stock': s.get('waha_group_low_stock', '0') == '1',
        'waha_tpl_assigned': s.get('waha_tpl_assigned', ''),
        'waha_tpl_submitted': s.get('waha_tpl_submitted', ''),
        'waha_tpl_validated_approved': s.get('waha_tpl_validated_approved', ''),
        'waha_tpl_validated_rejected': s.get('waha_tpl_validated_rejected', ''),
        'waha_tpl_low_stock': s.get('waha_tpl_low_stock', ''),
    }


def _require_waha_unlocked():
    """Enforce server-side WAHA admin password lock; returns 423 response tuple if locked, else None."""
    token = _get_bearer_token()
    with SESSIONS_LOCK:
        sess = ACTIVE_SESSIONS.get(token) if token else None
        until = sess.get('waha_unlocked_until') if sess else None
    if not until or datetime.datetime.now() >= until:
        return jsonify({'message': 'WAHA settings are locked. Unlock with Admin password first.', 'locked': True}), 423
    return None


@app.route('/api/settings/waha/lock_status', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_lock_status_api():
    token = _get_bearer_token()
    with SESSIONS_LOCK:
        sess = ACTIVE_SESSIONS.get(token) if token else None
        until = sess.get('waha_unlocked_until') if sess else None
    now = datetime.datetime.now()
    unlocked = bool(until and now < until)
    remaining = int((until - now).total_seconds()) if unlocked else 0
    return jsonify({'unlocked': unlocked, 'seconds_remaining': remaining})


@app.route('/api/settings/waha/unlock', methods=['POST'])
@login_required(['coordinator'], permission='waha')
@limiter.limit('5 per 15 minutes')
def waha_unlock_api():
    """Verify an Admin (Coordinator) password before allowing access to WAHA parameters."""
    data = _get_json_body()
    password = data.get('password') if isinstance(data.get('password'), str) else ''
    if not password:
        return jsonify({'message': 'Admin password is required'}), 400

    db = get_db()
    current_user = get_current_user()
    # Accept the current coordinator's password, or any active coordinator's password if a delegated user was granted waha access
    coords = db.execute("SELECT id, username, password FROM users WHERE role = 'coordinator' AND is_active = 1").fetchall()
    matched = any(check_password_hash(c['password'], password) for c in coords)
    if not matched:
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'WAHA_UNLOCK_FAILED', 'Incorrect admin password for WAHA settings')
        db.commit()
        return jsonify({'message': 'Incorrect Admin password'}), 403

    token = _get_bearer_token()
    with SESSIONS_LOCK:
        sess = ACTIVE_SESSIONS.get(token) if token else None
        if sess is not None:
            sess['waha_unlocked_until'] = datetime.datetime.now() + datetime.timedelta(minutes=15)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'WAHA_UNLOCKED', 'Unlocked WAHA parameters with admin password (15 min)')
    db.commit()
    return jsonify({'unlocked': True, 'seconds_remaining': 900, 'message': 'WAHA settings unlocked for 15 minutes'})


@app.route('/api/settings/waha/lock', methods=['POST'])
@login_required(['coordinator'], permission='waha')
def waha_lock_api():
    token = _get_bearer_token()
    with SESSIONS_LOCK:
        sess = ACTIVE_SESSIONS.get(token) if token else None
        if sess is not None:
            sess.pop('waha_unlocked_until', None)
    return jsonify({'unlocked': False, 'message': 'WAHA settings locked'})


@app.route('/api/settings/waha', methods=['GET', 'PUT'])
@login_required(['coordinator'], permission='waha')
def waha_settings_api():
    db = get_db()
    current_user = get_current_user()

    if request.method == 'GET':
        return jsonify(_serialize_waha_settings(load_waha_settings(db)))

    lock_err = _require_waha_unlocked()
    if lock_err is not None:
        return lock_err

    data = _get_json_body()
    raw_url = _clean_str(data.get('waha_url')) or 'http://localhost:3000'
    ok_url, clean_url = validate_waha_url(raw_url)
    if not ok_url:
        return jsonify({'message': clean_url}), 400

    raw_session = _clean_str(data.get('waha_session')) or 'default'
    ok_sess, clean_session = validate_waha_session(raw_session)
    if not ok_sess:
        return jsonify({'message': clean_session}), 400

    updates = {
        'waha_enabled': bool(data.get('waha_enabled', False)),
        'waha_url': clean_url,
        'waha_session': clean_session,
        'waha_default_country_code': _clean_str(data.get('waha_default_country_code')),
        'waha_notify_assigned': bool(data.get('waha_notify_assigned', True)),
        'waha_notify_submitted': bool(data.get('waha_notify_submitted', True)),
        'waha_notify_validated': bool(data.get('waha_notify_validated', True)),
        'waha_notify_low_stock': bool(data.get('waha_notify_low_stock', True)),
        'waha_worker_lang': _clean_str(data.get('waha_worker_lang')) if _clean_str(data.get('waha_worker_lang')) in ('auto', 'en', 'fr', 'ar') else 'auto',
        'waha_send_images': bool(data.get('waha_send_images', True)),
        'waha_group_id': _clean_str(data.get('waha_group_id')),
        'waha_group_lang': _clean_str(data.get('waha_group_lang')) if _clean_str(data.get('waha_group_lang')) in ('en', 'fr', 'ar') else 'en',
        'waha_group_assigned': bool(data.get('waha_group_assigned', False)),
        'waha_group_submitted': bool(data.get('waha_group_submitted', False)),
        'waha_group_validated': bool(data.get('waha_group_validated', False)),
        'waha_group_low_stock': bool(data.get('waha_group_low_stock', False)),
        'waha_tpl_assigned': data.get('waha_tpl_assigned', '') if isinstance(data.get('waha_tpl_assigned', ''), str) else '',
        'waha_tpl_submitted': data.get('waha_tpl_submitted', '') if isinstance(data.get('waha_tpl_submitted', ''), str) else '',
        'waha_tpl_validated_approved': data.get('waha_tpl_validated_approved', '') if isinstance(data.get('waha_tpl_validated_approved', ''), str) else '',
        'waha_tpl_validated_rejected': data.get('waha_tpl_validated_rejected', '') if isinstance(data.get('waha_tpl_validated_rejected', ''), str) else '',
        'waha_tpl_low_stock': data.get('waha_tpl_low_stock', '') if isinstance(data.get('waha_tpl_low_stock', ''), str) else '',
    }
    if data.get('clear_api_key'):
        updates['waha_api_key'] = ''
    elif data.get('waha_api_key'):
        updates['waha_api_key'] = _clean_str(data.get('waha_api_key'))

    saved = save_waha_settings(db, updates)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_WAHA_SETTINGS', f"Updated WAHA WhatsApp settings (enabled={saved['waha_enabled'] == '1'})")
    db.commit()
    res = _serialize_waha_settings(saved)
    res['message'] = 'WAHA settings saved successfully'
    return jsonify(res)


@app.route('/api/settings/waha/logs', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_delivery_logs_api():
    db = get_db()
    rows = db.execute(
        "SELECT id, created_at, username, action, details FROM audit_logs "
        "WHERE action LIKE 'WAHA_%' OR action = 'TEST_WAHA_MESSAGE' "
        "ORDER BY id DESC LIMIT 20"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route('/api/settings/waha/status', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_status_api():
    db = get_db()
    settings = load_waha_settings(db)
    return jsonify(check_waha_status(settings))


@app.route('/api/settings/waha/session/start', methods=['POST'])
@login_required(['coordinator'], permission='waha')
def waha_start_session_api():
    lock_err = _require_waha_unlocked()
    if lock_err is not None:
        return lock_err
    db = get_db()
    settings = load_waha_settings(db)
    res = start_waha_session(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/qr', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_qr_api():
    lock_err = _require_waha_unlocked()
    if lock_err is not None:
        return lock_err
    db = get_db()
    settings = load_waha_settings(db)
    res = get_waha_qr(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/groups', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_groups_api():
    lock_err = _require_waha_unlocked()
    if lock_err is not None:
        return lock_err
    db = get_db()
    settings = load_waha_settings(db)
    res = list_waha_groups(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/test', methods=['POST'])
@login_required(['coordinator'], permission='waha')
def waha_test_message_api():
    lock_err = _require_waha_unlocked()
    if lock_err is not None:
        return lock_err
    db = get_db()
    current_user = get_current_user()
    data = _get_json_body()
    phone = _clean_str(data.get('phone'))
    message = _clean_str(data.get('message')) or 'Test message from Sanitation Operations (WAHA connected).'
    image_b64 = data.get('image') if isinstance(data.get('image'), str) else ''

    if not phone:
        return jsonify({'message': 'Recipient WhatsApp phone number is required'}), 400

    settings = load_waha_settings(db)
    if image_b64:
        from utils.waha_service import send_whatsapp_image
        rel_fn = save_base64_image(image_b64, 'waha_test')
        if not rel_fn:
            return jsonify({'message': 'Invalid or oversized test image'}), 400
        ok, detail = send_whatsapp_image(settings, phone, rel_fn, message)
    else:
        ok, detail = send_whatsapp_text(settings, phone, message)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'TEST_WAHA_MESSAGE', f"Test WhatsApp to {phone}: {'OK' if ok else detail}")
    db.commit()
    if ok:
        return jsonify({'success': True, 'message': 'Test WhatsApp message sent'})
    return jsonify({'success': False, 'message': detail}), 502


@app.route('/api/settings/email', methods=['GET', 'PUT'])
@login_required(['coordinator'])
def email_settings_api():
    db = get_db()
    current_user = get_current_user()

    def _serialize(s):
        return {
            'smtp_enabled': s.get('smtp_enabled') == '1',
            'smtp_host': s.get('smtp_host', 'smtp.gmail.com'),
            'smtp_port': s.get('smtp_port', '465'),
            'smtp_email': s.get('smtp_email', ''),
            'has_smtp_password': bool(s.get('smtp_password')),
        }

    if request.method == 'GET':
        return jsonify(_serialize(load_email_settings(db)))

    data = _get_json_body()
    smtp_host = _clean_str(data.get('smtp_host')) or 'smtp.gmail.com'
    if any(ch.isspace() for ch in smtp_host):
        return jsonify({'message': 'Invalid SMTP host'}), 400
    try:
        smtp_port = int(str(data.get('smtp_port') or '465').strip())
        if not (1 <= smtp_port <= 65535):
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({'message': 'SMTP port must be between 1 and 65535'}), 400

    updates = {
        'smtp_enabled': bool(data.get('smtp_enabled', False)),
        'smtp_host': smtp_host,
        'smtp_port': str(smtp_port),
        'smtp_email': _clean_str(data.get('smtp_email')),
    }
    if data.get('clear_smtp_password'):
        updates['smtp_password'] = ''
    elif data.get('smtp_password'):
        # Strip spaces Google displays in 16-char App Passwords (e.g. "abcd efgh ijkl mnop")
        updates['smtp_password'] = ''.join(str(data['smtp_password']).split())

    saved = save_email_settings(db, updates)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_EMAIL_SETTINGS', f"Updated Gmail recovery settings (enabled={saved['smtp_enabled'] == '1'})")
    db.commit()
    res = _serialize(saved)
    res['message'] = 'Gmail recovery settings saved successfully'
    return jsonify(res)


@app.route('/api/settings/email/test', methods=['POST'])
@login_required(['coordinator'])
def email_test_api():
    db = get_db()
    current_user = get_current_user()
    data = request.json or {}
    to_email = (data.get('email') or current_user.get('email') or '').strip()
    if not to_email:
        return jsonify({'message': 'Enter a Gmail address first'}), 400
    settings = load_email_settings(db)
    ok, detail = send_email_tls(
        settings,
        to_email,
        'Test Email — Sanitation Operations Password Recovery',
        'Your Gmail SMTP recovery configuration is working correctly over TLS.',
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'TEST_EMAIL', f"Test recovery email to {to_email}: {'OK' if ok else detail}")
    db.commit()
    if ok:
        return jsonify({'success': True, 'message': f'Test email sent to {to_email}'})
    return jsonify({'success': False, 'message': detail}), 502


@app.route('/api/backup', methods=['POST'])
@login_required(['coordinator'])
def trigger_manual_backup():
    db = get_db()
    current_user = get_current_user()
    backup_db()
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'MANUAL_BACKUP', 'Coordinator triggered database backup')
    db.commit()
    return jsonify({'message': 'Backup created successfully'})

def get_local_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # doesn't even have to be reachable
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        IP = '127.0.0.1'
    finally:
        s.close()
    return IP

# --- Application Startup ---
if __name__ == '__main__':
    init_db()
    # Start background backup scheduler thread only when running the server directly
    threading.Thread(target=backup_scheduler, daemon=True).start()
    local_ip = get_local_ip()
    print("\n" + "=" * 60)
    print("   SANITISATION APP - LOCAL WI-FI ACCESS INFO")
    print("=" * 60)
    print(f" * Server Local IP: {local_ip}")
    print(f" * Access URL for devices on the same Wi-Fi:")
    print(f"   -> http://{local_ip}:5000")
    print("=" * 60 + "\n")
    debug_mode = os.environ.get('FLASK_DEBUG') == '1'
    app.run(host='0.0.0.0', port=5000, debug=debug_mode)
