import os
import sys
import sqlite3
import json
import datetime
import shutil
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
DATABASE = 'database.db'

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
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
        # Enable Foreign Keys
        db.execute("PRAGMA foreign_keys = ON;")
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
        with app.app_context():
            db = get_db()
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
    auth_header = request.headers.get('Authorization', None)
    token = None
    if auth_header and auth_header.startswith('Bearer '):
        token = auth_header.split(' ', 1)[1]

    if not token:
        return None

    if token not in ACTIVE_SESSIONS:
        # Try to restore session from DB
        try:
            db = get_db()
            row = db.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
            if row:
                sess = parse_session_row(row)
                if not is_session_expired(sess):
                    ACTIVE_SESSIONS[token] = sess
        except Exception as e:
            logger.error('Error restoring session from DB: %s', str(e))

    if token in ACTIVE_SESSIONS:
        session = ACTIVE_SESSIONS[token]
        # Check both inactivity timeout (15 min) and absolute max-age (8 hours)
        if is_session_expired(session):
            logger.info('Session expired for token (inactivity or shift end), removing.')
            del ACTIVE_SESSIONS[token]
            # Remove from persistent DB
            try:
                db = get_db()
                db.execute("DELETE FROM sessions WHERE token = ?", (token,))
                db.commit()
            except Exception:
                pass
            return None
        now = datetime.datetime.now()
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
        return session['user']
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
            db = sqlite3.connect(DATABASE)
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
    """Performs SQLite database backup, keeping only the last 10 backups."""
    try:
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_file = f"backups/database_{timestamp}.db"
        shutil.copyfile(DATABASE, backup_file)

        # Remove old backups if exceeding 10
        backups = sorted([f for f in os.listdir('backups') if f.endswith('.db')])
        while len(backups) > 10:
            os.remove(os.path.join('backups', backups.pop(0)))
        logger.info('Automatic backup created: %s', backup_file)
    except Exception as e:
        logger.error('Backup Error: %s', str(e))

def backup_scheduler():
    """Runs in a background thread to copy the database file every 24 hours."""
    while True:
        time.sleep(24 * 3600)  # Wait 24 hours
        backup_db()

# Start background backup scheduler thread
threading.Thread(target=backup_scheduler, daemon=True).start()

# --- Page Routes ---
@app.route('/')
def index_page():
    return render_template('index.html')

@app.route('/static/uploads/<path:filename>')
def serve_uploads(filename):
    return send_from_directory('static/uploads', filename)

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
    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()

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

    # --- Step 6: Wrong password — increment failed_attempts ---
    current_attempts = (user['failed_attempts'] or 0) + 1
    MAX_ATTEMPTS = 5
    LOCKOUT_MINUTES = 5

    if current_attempts >= MAX_ATTEMPTS:
        # Lock the account for 5 minutes
        locked_until_dt = now + datetime.timedelta(minutes=LOCKOUT_MINUTES)
        locked_until_str = locked_until_dt.strftime('%Y-%m-%d %H:%M:%S')
        db.execute(
            "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
            (current_attempts, locked_until_str, user['id'])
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
        db.execute(
            "UPDATE users SET failed_attempts = ? WHERE id = ?",
            (current_attempts, user['id'])
        )
        db.commit()
        logger.warning('Failed login attempt %d/%d for user: %s', current_attempts, MAX_ATTEMPTS, username)
        return jsonify({
            'message': f'Incorrect password. You have {remaining} attempt(s) remaining.',
            'attempts_remaining': remaining
        }), 401


@app.route('/api/auth/register', methods=['POST'])
@limiter.limit('10 per hour')
def auth_register():
    data = request.json or {}
    username = data.get('username')
    password = data.get('password')
    name = data.get('name')
    role = data.get('role')
    
    if not username or not password or not name or not role:
        return jsonify({'message': 'Missing required registration fields'}), 400
        
    db = get_db()
    existing = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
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
    data = request.json or {}
    username = data.get('username')
    name = data.get('name')
    
    if not username or not name:
        return jsonify({'message': 'Missing username or name'}), 400
        
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND is_active = 1",
        (username.strip(), name.strip())
    ).fetchone()
    
    if not user:
        return jsonify({'message': 'Verification failed. Username and Full Name do not match our records.'}), 404
        
    db.execute("UPDATE users SET reset_requested = 1 WHERE id = ?", (user['id'],))
    log_audit(user['id'], user['username'], user['role'], 'REQUEST_RESET', 'Requested password/PIN reset from Coordinator')
    db.commit()
    return jsonify({'message': 'Reset request submitted successfully. Contact coordinator for the reset code.'})


@app.route('/api/auth/recover', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_recover():
    data = request.json or {}
    username = data.get('username')
    name = data.get('name')
    reset_code = data.get('reset_code')
    
    if not username or not name or not reset_code:
        return jsonify({'message': 'Missing username, name, or reset code'}), 400
        
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND reset_code = ? AND is_active = 1",
        (username.strip(), name.strip(), reset_code.strip())
    ).fetchone()
    
    if not user:
        return jsonify({'message': 'Verification failed. Username, Full Name, or Reset Code do not match.'}), 404
        
    if user['reset_code_expires']:
        expires_dt = datetime.datetime.strptime(user['reset_code_expires'], '%Y-%m-%d %H:%M:%S')
        if datetime.datetime.now() > expires_dt:
            return jsonify({'message': 'Reset code has expired.'}), 400
            
    return jsonify({
        'status': 'success',
        'role': user['role'],
        'requires_reset': True
    })


@app.route('/api/auth/reset_password', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_reset_password():
    data = request.json or {}
    username = data.get('username')
    name = data.get('name')
    reset_code = data.get('reset_code')
    new_password = data.get('new_password')
    
    if not username or not name or not reset_code or not new_password:
        return jsonify({'message': 'Missing required fields'}), 400
        
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND LOWER(name) = LOWER(?) AND reset_code = ? AND is_active = 1",
        (username.strip(), name.strip(), reset_code.strip())
    ).fetchone()
    
    if not user:
        return jsonify({'message': 'Verification failed. User or reset code not found.'}), 404
        
    if user['reset_code_expires']:
        expires_dt = datetime.datetime.strptime(user['reset_code_expires'], '%Y-%m-%d %H:%M:%S')
        if datetime.datetime.now() > expires_dt:
            return jsonify({'message': 'Reset code has expired.'}), 400
            
    hashed_pwd = generate_password_hash(new_password)
    db.execute("UPDATE users SET password = ?, reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?", 
               (hashed_pwd, user['id']))
    _revoke_user_sessions(db, user['id'])
    log_audit(user['id'], user['username'], user['role'], 'RESET_PASSWORD', 'Password reset via coordinator reset code')
    db.commit()
    return jsonify({'message': 'Password reset successfully!'})


def _revoke_user_sessions(db, user_id):
    """Immediately revoke all in-memory and persisted sessions for a given user."""
    tokens_to_remove = [t for t, s in list(ACTIVE_SESSIONS.items()) if s['user']['id'] == user_id]
    for t in tokens_to_remove:
        ACTIVE_SESSIONS.pop(t, None)
    rows = db.execute("SELECT token, user_json FROM sessions").fetchall()
    for r in rows:
        try:
            if json.loads(r['user_json']).get('id') == user_id:
                db.execute("DELETE FROM sessions WHERE token = ?", (r['token'],))
        except Exception:
            pass


@app.route('/api/auth/coordinator_forgot', methods=['POST'])
@limiter.limit('3 per 15 minutes')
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
    if channel in ('both', 'email') and user['email']:
        email_cfg = load_email_settings(db)
        if email_cfg.get('smtp_enabled') == '1' and email_cfg.get('smtp_email') and email_cfg.get('smtp_password'):
            subj, body = build_recovery_otp_email(lang, user['username'], otp, expires_minutes=10)
            ok, detail = send_email_tls(email_cfg, user['email'], subj, body)
            if ok:
                sent_channels.append('email')
            else:
                logger.warning('Coordinator recovery email failed for %s: %s', user['username'], detail)

    if channel in ('both', 'whatsapp') and user['phone']:
        waha_cfg = load_waha_settings(db)
        if waha_cfg.get('waha_enabled') == '1':
            wa_msg = build_recovery_otp_whatsapp(lang, user['username'], otp, expires_minutes=10)
            ok, detail = send_whatsapp_text(waha_cfg, user['phone'], wa_msg)
            if ok:
                sent_channels.append('whatsapp')
            else:
                logger.warning('Coordinator recovery WhatsApp failed for %s: %s', user['username'], detail)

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


@app.route('/api/auth/coordinator_reset', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def auth_coordinator_reset():
    """Verify hashed 6-digit OTP (max 5 attempts, 10-min expiry), set strong password, and revoke all sessions."""
    data = request.json or {}
    identifier = (data.get('identifier') or data.get('username') or '').strip()
    reset_code = (data.get('reset_code') or '').strip()
    new_password = data.get('new_password') or ''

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
        attempts = (user['reset_attempts'] or 0) + 1
        if attempts >= 5:
            db.execute("UPDATE users SET reset_code = NULL, reset_code_expires = NULL, reset_attempts = 0 WHERE id = ?", (user['id'],))
            log_audit(user['id'], user['username'], user['role'], 'COORDINATOR_RECOVERY_LOCKED', 'OTP invalidated after 5 failed attempts')
            db.commit()
            return jsonify({'message': 'Too many invalid attempts. Recovery code has been invalidated; please request a new one.'}), 400
        db.execute("UPDATE users SET reset_attempts = ? WHERE id = ?", (attempts, user['id']))
        db.commit()
        return jsonify({'message': f'Invalid recovery code. {5 - attempts} attempt(s) remaining.'}), 400

    hashed_pwd = generate_password_hash(new_password)
    db.execute(
        "UPDATE users SET password = ?, reset_code = NULL, reset_code_expires = NULL, "
        "reset_attempts = 0, failed_attempts = 0, locked_until = NULL WHERE id = ?",
        (hashed_pwd, user['id'])
    )
    _revoke_user_sessions(db, user['id'])
    log_audit(user['id'], user['username'], user['role'], 'COORDINATOR_SELF_PASSWORD_RESET', 'Password reset via verified Gmail/WhatsApp OTP; all sessions revoked')
    db.commit()
    return jsonify({'message': 'Password reset successfully! All previous sessions were signed out.'})


# --- User Management API (Coordinator for writes; Supervisor can read active directory for task assignment) ---
@app.route('/api/users', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor'])
def users_list_create():
    db = get_db()
    current_user = get_current_user()
    
    if request.method == 'GET':
        rows = db.execute("SELECT id, username, name, role, phone, email, permissions, is_approved, is_active, profile_image, reset_requested, created_at FROM users").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d['permissions'] = _parse_user_permissions(d.get('permissions'))
            out.append(d)
        return jsonify(out)
        
    # POST (Coordinator only)
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden. Only coordinators can create users.'}), 403
    data = request.json or {}
    username = data.get('username')
    password = data.get('password')
    name = data.get('name')
    role = data.get('role')
    phone = (data.get('phone') or '').strip() or None
    email = (data.get('email') or '').strip() or None
    perms_list = _parse_user_permissions(data.get('permissions')) if 'permissions' in data else None
    perms_json = json.dumps(perms_list) if perms_list is not None else None
    
    if not username or not password or not name or not role:
        return jsonify({'message': 'Missing required user fields'}), 400
        
    existing = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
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
@login_required(['coordinator'])
def users_update_delete(user_id):
    db = get_db()
    current_user = get_current_user()
    
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        return jsonify({'message': 'User not found'}), 404
        
    if request.method == 'PUT':
        data = request.json or {}
        name = data.get('name', user['name'])
        username = data.get('username')
        role = data.get('role', user['role'])
        is_active = data.get('is_active', user['is_active'])
        password = data.get('password')
        phone = (data.get('phone').strip() or None) if 'phone' in data and data.get('phone') is not None else user['phone']
        email = (data.get('email').strip() or None) if 'email' in data and data.get('email') is not None else user['email']
        if 'permissions' in data:
            if data['permissions'] is None:
                perms_json = None
            else:
                parsed_p = _parse_user_permissions(data['permissions'])
                perms_json = json.dumps(parsed_p) if parsed_p is not None else None
        else:
            perms_json = user['permissions']
        profile_image_b64 = data.get('profile_image')
        
        updated_username = username.strip() if username else user['username']
        if not updated_username:
            return jsonify({'message': 'Username cannot be empty'}), 400
            
        # Check if username is already taken by another user
        if updated_username.lower() != user['username'].lower():
            existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?) AND id != ?", (updated_username, user_id)).fetchone()
            if existing:
                return jsonify({'message': 'Username is already taken'}), 400
                
        profile_image_fn = user['profile_image']
        if profile_image_b64:
            profile_image_fn = save_base64_image(profile_image_b64, 'profile_avatar')
            
        if password:
            hashed_pwd = generate_password_hash(password)
            db.execute("UPDATE users SET username=?, name=?, role=?, phone=?, email=?, permissions=?, is_active=?, password=?, profile_image=? WHERE id=?", 
                       (updated_username, name, role, phone, email, perms_json, is_active, hashed_pwd, profile_image_fn, user_id))
        else:
            db.execute("UPDATE users SET username=?, name=?, role=?, phone=?, email=?, permissions=?, is_active=?, profile_image=? WHERE id=?", 
                       (updated_username, name, role, phone, email, perms_json, is_active, profile_image_fn, user_id))
        db.commit()
        
        # Update active sessions if any exist for the modified user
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
            for token, session in ACTIVE_SESSIONS.items():
                if session['user']['id'] == user_id:
                    session['user'] = updated_user_data
                    db.execute("UPDATE sessions SET user_json = ? WHERE token = ?", (json.dumps(updated_user_data), token))
            db.commit()
            
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_USER', f"Updated user {updated_username}")
        return jsonify({'message': 'User updated successfully'})
        
    # DELETE (Soft Deactivate)
    db.execute("UPDATE users SET is_active = 0 WHERE id = ?", (user_id,))
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DEACTIVATE_USER', f"Deactivated user {user['username']}")
    db.commit()
    return jsonify({'message': 'User deactivated successfully'})


@app.route('/api/users/<int:user_id>/reset_code', methods=['POST'])
@login_required(['coordinator'])
def users_generate_reset_code(user_id):
    import secrets
    db = get_db()
    current_user = get_current_user()
    
    user = db.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,)).fetchone()
    if not user:
        return jsonify({'message': 'User not found or inactive'}), 404
        
    code = f"{secrets.randbelow(900000) + 100000}"
    expires_at = (datetime.datetime.now() + datetime.timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')
    
    db.execute(
        "UPDATE users SET reset_code = ?, reset_code_expires = ?, reset_requested = 0 WHERE id = ?",
        (code, expires_at, user_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'GENERATE_RESET_CODE', f"Generated reset code for {user['username']}")
    db.commit()
    return jsonify({'reset_code': code})


@app.route('/api/users/approve/<int:user_id>', methods=['POST'])
@login_required(['coordinator'])
def users_approve(user_id):
    db = get_db()
    current_user = get_current_user()
    
    data = request.json or {}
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
        
    data = request.json or {}
    name = data.get('name')
    username = data.get('username')
    password = data.get('password')
    profile_image_b64 = data.get('profile_image')
    
    db = get_db()
    db_user = db.execute("SELECT * FROM users WHERE id = ?", (user['id'],)).fetchone()
    if not db_user:
        return jsonify({'message': 'User not found'}), 404
        
    updated_name = name if name else db_user['name']
    updated_username = username.strip() if username else db_user['username']
    updated_phone = (data.get('phone').strip() or None) if 'phone' in data and data.get('phone') is not None else db_user['phone']
    updated_email = (data.get('email').strip() or None) if 'email' in data and data.get('email') is not None else db_user['email']
    updated_profile_image = db_user['profile_image']
    
    if not updated_username:
        return jsonify({'message': 'Username cannot be empty'}), 400
        
    # Check if username is already taken by another user
    if updated_username.lower() != db_user['username'].lower():
        existing = db.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?) AND id != ?", (updated_username, user['id'])).fetchone()
        if existing:
            return jsonify({'message': 'Username is already taken'}), 400
            
    if profile_image_b64:
        updated_profile_image = save_base64_image(profile_image_b64, 'profile_avatar')
        
    if password:
        hashed_pwd = generate_password_hash(password)
        db.execute("UPDATE users SET username = ?, name = ?, phone = ?, email = ?, password = ?, profile_image = ? WHERE id = ?",
                   (updated_username, updated_name, updated_phone, updated_email, hashed_pwd, updated_profile_image, user['id']))
    else:
        db.execute("UPDATE users SET username = ?, name = ?, phone = ?, email = ?, profile_image = ? WHERE id = ?",
                   (updated_username, updated_name, updated_phone, updated_email, updated_profile_image, user['id']))
                   
    db.commit()
    
    # Update active sessions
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
    
    for token, session in ACTIVE_SESSIONS.items():
        if session['user']['id'] == user['id']:
            session['user'] = updated_user_data
            db.execute("UPDATE sessions SET user_json = ? WHERE token = ?", (json.dumps(updated_user_data), token))
            
    db.commit()
            
    log_audit(user['id'], updated_username, user['role'], 'UPDATE_PROFILE', f"Updated their own profile details")
    
    return jsonify({'message': 'Profile updated successfully', 'user': updated_user_data})

@app.route('/api/users/profile/language', methods=['POST'])
@login_required()
def update_profile_language():
    user = get_current_user()
    if not user:
        return jsonify({'message': 'Unauthorized'}), 401
    lang = request.json.get('language')
    if lang not in ['en', 'fr', 'ar']:
        return jsonify({'message': 'Invalid language choice'}), 400
    db = get_db()
    db.execute("UPDATE users SET language = ? WHERE id = ?", (lang, user['id']))
    
    # Update current session dictionary if active
    for token, session in ACTIVE_SESSIONS.items():
        if session['user']['id'] == user['id']:
            session['user']['language'] = lang
            
    db.commit()
    return jsonify({'message': 'Language updated successfully'})

# --- Facility Hierarchy API ---
@app.route('/api/facility', methods=['GET', 'POST'])
@login_required(['coordinator', 'supervisor'])
def facility_list_create():
    db = get_db()
    current_user = get_current_user()
    
    if request.method == 'GET':
        rows = db.execute("SELECT * FROM facility_nodes WHERE is_active = 1").fetchall()
        return jsonify([dict(r) for r in rows])
        
    # POST (Coordinator only can create/modify)
    if current_user['role'] != 'coordinator':
        return jsonify({'message': 'Forbidden'}), 403
        
    data = request.json or {}
    parent_id = data.get('parent_id')
    type = data.get('type')
    name = data.get('name')
    description = data.get('description')
    assigned_protocol_id = data.get('assigned_protocol_id')
    
    if not type or not name:
        return jsonify({'message': 'Missing required fields'}), 400
        
    db.execute(
        "INSERT INTO facility_nodes (parent_id, type, name, description, assigned_protocol_id) VALUES (?, ?, ?, ?, ?)",
        (parent_id or None, type, name, description, assigned_protocol_id or None)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_FACILITY_NODE', f"Created node {name} ({type})")
    db.commit()
    return jsonify({'message': 'Facility node created successfully'})

@app.route('/api/facility/<int:node_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator'])
def facility_update_delete(node_id):
    db = get_db()
    current_user = get_current_user()
    
    node = db.execute("SELECT * FROM facility_nodes WHERE id = ?", (node_id,)).fetchone()
    if not node:
        return jsonify({'message': 'Node not found'}), 404
        
    if request.method == 'PUT':
        data = request.json or {}
        name = data.get('name', node['name'])
        description = data.get('description', node['description'])
        status = data.get('status', node['status'])
        assigned_protocol_id = data.get('assigned_protocol_id')
        
        actual_protocol = assigned_protocol_id if assigned_protocol_id != "" else None
        
        db.execute(
            "UPDATE facility_nodes SET name = ?, description = ?, status = ?, assigned_protocol_id = ? WHERE id = ?",
            (name, description, status, actual_protocol, node_id)
        )
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'UPDATE_FACILITY_NODE', f"Updated node {name}")
        db.commit()
        return jsonify({'message': 'Facility node updated successfully'})
        
    # DELETE (Soft delete)
    db.execute("UPDATE facility_nodes SET is_active = 0 WHERE id = ?", (node_id,))
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_FACILITY_NODE', f"Soft deleted node {node['name']}")
    db.commit()
    return jsonify({'message': 'Facility node removed successfully'})

# --- Sanitation Protocol Management API ---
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
        
    # POST (Coordinator or Supervisor)
    data = request.json or {}
    name = data.get('name')
    description = data.get('description')
    steps = data.get('steps', [])
    estimated_duration = data.get('estimated_duration')
    requirements = data.get('requirements', [])
    # Trilingual fields (optional)
    name_fr = data.get('name_fr') or None
    description_fr = data.get('description_fr') or None
    steps_fr = data.get('steps_fr', [])
    name_ar = data.get('name_ar') or None
    description_ar = data.get('description_ar') or None
    steps_ar = data.get('steps_ar', [])

    if not name or not steps or not estimated_duration:
        return jsonify({'message': 'Missing required protocol fields'}), 400

    cursor = db.cursor()
    cursor.execute(
        "INSERT INTO protocols (name, description, steps, estimated_duration, "
        "name_fr, description_fr, steps_fr, name_ar, description_ar, steps_ar) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (name, description, json.dumps(steps), estimated_duration,
         name_fr, description_fr, json.dumps(steps_fr) if steps_fr else None,
         name_ar, description_ar, json.dumps(steps_ar) if steps_ar else None)
    )
    protocol_id = cursor.lastrowid

    for r in requirements:
        cursor.execute(
            "INSERT INTO protocol_requirements (protocol_id, item_id, quantity_required) VALUES (?, ?, ?)",
            (protocol_id, r['item_id'], r['quantity_required'])
        )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_PROTOCOL', f"Created protocol {name}")
    db.commit()
    return jsonify({'message': 'Sanitation protocol created successfully'})

@app.route('/api/protocols/<int:protocol_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'])
def protocols_update_delete(protocol_id):
    db = get_db()
    current_user = get_current_user()
    
    proto = db.execute("SELECT * FROM protocols WHERE id = ?", (protocol_id,)).fetchone()
    if not proto:
        return jsonify({'message': 'Protocol not found'}), 404
        
    if request.method == 'PUT':
        data = request.json or {}
        name = data.get('name', proto['name'])
        description = data.get('description', proto['description'])
        steps = data.get('steps', json.loads(proto['steps']))
        estimated_duration = data.get('estimated_duration', proto['estimated_duration'])
        requirements = data.get('requirements', [])
        # Trilingual fields (use existing value if key absent from payload)
        name_fr = data.get('name_fr', proto['name_fr']) or None
        description_fr = data.get('description_fr', proto['description_fr']) or None
        steps_fr = data.get('steps_fr', json.loads(proto['steps_fr']) if proto['steps_fr'] else [])
        name_ar = data.get('name_ar', proto['name_ar']) or None
        description_ar = data.get('description_ar', proto['description_ar']) or None
        steps_ar = data.get('steps_ar', json.loads(proto['steps_ar']) if proto['steps_ar'] else [])

        db.execute(
            "UPDATE protocols SET name = ?, description = ?, steps = ?, estimated_duration = ?, "
            "name_fr = ?, description_fr = ?, steps_fr = ?, "
            "name_ar = ?, description_ar = ?, steps_ar = ? WHERE id = ?",
            (name, description, json.dumps(steps), estimated_duration,
             name_fr, description_fr, json.dumps(steps_fr) if steps_fr else None,
             name_ar, description_ar, json.dumps(steps_ar) if steps_ar else None,
             protocol_id)
        )

        db.execute("DELETE FROM protocol_requirements WHERE protocol_id = ?", (protocol_id,))
        for r in requirements:
            db.execute(
                "INSERT INTO protocol_requirements (protocol_id, item_id, quantity_required) VALUES (?, ?, ?)",
                (protocol_id, r['item_id'], r['quantity_required'])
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
        
    data = request.json or {}
    name = data.get('name')
    category = data.get('category')
    stock = data.get('stock', 0.0)
    min_stock = data.get('min_stock', 0.0)
    unit = data.get('unit')
    
    if not name or not category or not unit:
        return jsonify({'message': 'Missing required fields'}), 400
        
    db.execute(
        "INSERT INTO inventory (name, category, stock, min_stock, unit) VALUES (?, ?, ?, ?, ?)",
        (name, category, stock, min_stock, unit)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_INVENTORY_ITEM', f"Created inventory item {name}")
    db.commit()
    return jsonify({'message': 'Inventory item added successfully'})

@app.route('/api/inventory/<int:item_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'])
def inventory_update_delete(item_id):
    db = get_db()
    current_user = get_current_user()
    
    item = db.execute("SELECT * FROM inventory WHERE id = ?", (item_id,)).fetchone()
    if not item:
        return jsonify({'message': 'Inventory item not found'}), 404
        
    if request.method == 'PUT':
        data = request.json or {}
        name = data.get('name', item['name'])
        category = data.get('category', item['category'])
        min_stock = data.get('min_stock', item['min_stock'])
        unit = data.get('unit', item['unit'])
        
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
                msg = build_low_stock_msg(r['language'] or 'en', item['name'], item['stock'], item['min_stock'], item['unit'], custom_template=tpl)
                messages.append((r['phone'], msg))
    if send_group:
        for item in low_items:
            msg = build_low_stock_msg(group_lang, item['name'], item['stock'], item['min_stock'], item['unit'], custom_template=tpl)
            messages.append((group_id, msg))
    if messages:
        dispatch_whatsapp_messages(settings, messages, on_result=_waha_log_callback(None, 'system', 'system', 'LOW_STOCK'))


def _notify_task_assignment(db, current_user, task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=False):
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
            lang = worker_row['language'] or 'en'
            msg = build_task_assigned_msg(lang, task_id, _proto_for(lang), n_name, s_name, worker_name=w_name, custom_template=tpl)
            messages.append((worker_row['phone'], msg))
        else:
            log_audit(current_user['id'], current_user['username'], current_user['role'], 'WAHA_SKIPPED',
                      f"[TASK_ASSIGNED #{task_id}] Assignee {w_name} has no WhatsApp phone number configured")
            db.commit()

        if notify_supervisor and sup_row and str(supervisor_id) != str(worker_id) and str(supervisor_id) != str(current_user['id']):
            if sup_row['phone']:
                lang = sup_row['language'] or 'en'
                msg = build_task_assigned_msg(lang, task_id, _proto_for(lang), n_name, s_name, worker_name=w_name, custom_template=tpl)
                messages.append((sup_row['phone'], msg))

    if send_group:
        glang = settings.get('waha_group_lang') or 'en'
        gmsg = build_task_assigned_msg(glang, task_id, _proto_for(glang), n_name, s_name, worker_name=w_name, custom_template=tpl)
        messages.append((group_id, gmsg))

    if messages:
        dispatch_whatsapp_messages(
            settings,
            messages,
            on_result=_waha_log_callback(current_user['id'], current_user['username'], current_user['role'], f'TASK_ASSIGNED #{task_id}')
        )


@app.route('/api/inventory/<int:item_id>/adjust', methods=['POST'])
@login_required(['coordinator', 'supervisor'])
def inventory_adjust_stock(item_id):
    db = get_db()
    current_user = get_current_user()
    
    item = db.execute("SELECT * FROM inventory WHERE id = ?", (item_id,)).fetchone()
    if not item:
        return jsonify({'message': 'Inventory item not found'}), 404
        
    data = request.json or {}
    quantity = data.get('quantity')
    notes = data.get('notes', '')
    
    if quantity is None:
        return jsonify({'message': 'Quantity is required'}), 400
        
    qty = float(quantity)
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
@login_required(['coordinator', 'supervisor'])
def inventory_logs():
    db = get_db()
    item_id = request.args.get('item_id')
    limit = min(int(request.args.get('limit', 500)), 2000)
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
@login_required(['coordinator', 'supervisor', 'worker', 'validator'])
def tasks_list_create():
    db = get_db()
    current_user = get_current_user()
    
    if request.method == 'GET':
        limit = min(int(request.args.get('limit', 500)), 2000)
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
        
    data = request.json or {}
    protocol_id = data.get('protocol_id')
    worker_id = data.get('worker_id')
    supervisor_id = data.get('supervisor_id') or current_user['id']
    node_id = data.get('node_id')
    photo_location_b64 = data.get('photo_location')
    
    if not protocol_id or not worker_id or not node_id:
        return jsonify({'message': 'Missing protocol, worker, or facility node'}), 400
        
    fn_location = save_base64_image(photo_location_b64, 'location') if photo_location_b64 else None
    
    cursor = db.execute(
        "INSERT INTO tasks (protocol_id, worker_id, supervisor_id, node_id, status, photo_location) VALUES (?, ?, ?, ?, 'assigned', ?)",
        (protocol_id, worker_id, supervisor_id, node_id, fn_location)
    )
    new_task_id = cursor.lastrowid
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'CREATE_TASK', f"Assigned protocol {protocol_id} on node {node_id} to user {worker_id} (supervisor {supervisor_id})")
    db.commit()

    _notify_task_assignment(db, current_user, new_task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=True)

    return jsonify({'message': 'Task created and assigned successfully'})


@app.route('/api/tasks/<int:task_id>', methods=['PUT', 'DELETE'])
@login_required(['coordinator', 'supervisor'])
def task_edit_delete(task_id):
    db = get_db()
    current_user = get_current_user()
    
    # Check if task exists
    task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404
        
    if request.method == 'DELETE':
        db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        log_audit(current_user['id'], current_user['username'], current_user['role'], 'DELETE_TASK', f"Deleted task {task_id}")
        db.commit()
        return jsonify({'message': 'Task deleted successfully'})
        
    # PUT
    data = request.json or {}
    protocol_id = data.get('protocol_id')
    worker_id = data.get('worker_id')
    supervisor_id = data.get('supervisor_id') or task['supervisor_id']
    node_id = data.get('node_id')
    status = data.get('status')
    notes = data.get('notes')
    photo_location = data.get('photo_location')
    
    if not protocol_id or not worker_id or not node_id:
        return jsonify({'message': 'Missing protocol, worker, or facility node'}), 400
        
    final_photo_location = task['photo_location']
    if photo_location:
        # Check if it is a new base64 string or an existing image path
        if photo_location.startswith('data:image') or ',' in photo_location or len(photo_location) > 200:
            fn = save_base64_image(photo_location, 'location')
            if fn:
                final_photo_location = fn
        else:
            final_photo_location = photo_location
    elif 'photo_location' in data and data['photo_location'] is None:
        final_photo_location = None
        
    assignee_changed = str(worker_id) != str(task['worker_id'])
    supervisor_changed = str(supervisor_id) != str(task['supervisor_id'])

    db.execute(
        "UPDATE tasks SET protocol_id = ?, worker_id = ?, supervisor_id = ?, node_id = ?, status = ?, notes = ?, photo_location = ? WHERE id = ?",
        (protocol_id, worker_id, supervisor_id, node_id, status or task['status'], notes or task['notes'], final_photo_location, task_id)
    )
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'EDIT_TASK', f"Edited task {task_id}")
    db.commit()

    if assignee_changed or supervisor_changed:
        _notify_task_assignment(db, current_user, task_id, protocol_id, node_id, worker_id, supervisor_id, notify_supervisor=supervisor_changed)

    return jsonify({'message': 'Task updated successfully'})

@app.route('/api/tasks/<int:task_id>/status', methods=['POST'])
@login_required(['worker', 'supervisor', 'coordinator'])
def task_status_update(task_id):
    db = get_db()
    current_user = get_current_user()
    
    data = request.json or {}
    status = data.get('status')
    
    task = db.execute("SELECT * FROM tasks WHERE id = ? AND worker_id = ?", (task_id, current_user['id'])).fetchone()
    if not task:
        return jsonify({'message': 'Task not found or unauthorized'}), 404
        
    now = datetime.datetime.now().isoformat()
    
    if status == 'accepted' and task['status'] in ['assigned', 'rejected']:
        db.execute("UPDATE tasks SET status = 'accepted' WHERE id = ?", (task_id,))
    elif status == 'in_progress' and task['status'] == 'accepted':
        photo_before_b64 = data.get('photo_before')
        fn_before = save_base64_image(photo_before_b64, 'before') if photo_before_b64 else None
        final_before = fn_before if fn_before else task['photo_before']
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
@login_required(['worker', 'supervisor', 'coordinator'])
def task_submit(task_id):
    db = get_db()
    current_user = get_current_user()
    
    task = db.execute("SELECT * FROM tasks WHERE id = ? AND worker_id = ?", (task_id, current_user['id'])).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404
        
    data = request.json or {}
    notes = data.get('notes')
    consumptions = data.get('consumptions', [])
    photo_before_b64 = data.get('photo_before')
    photo_after_b64 = data.get('photo_after')
    
    fn_before = save_base64_image(photo_before_b64, 'before')
    fn_after = save_base64_image(photo_after_b64, 'after')
    
    final_before = fn_before if fn_before else task['photo_before']
    final_after = fn_after if fn_after else task['photo_after']
    
    now = datetime.datetime.now().isoformat()
    
    db.execute("DELETE FROM task_consumptions WHERE task_id = ?", (task_id,))
    
    for c in consumptions:
        item_id = c['item_id']
        qty_used = float(c['quantity'])
        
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

        messages = []
        if send_indiv_sub:
            recipients = db.execute(
                "SELECT DISTINCT phone, language FROM users "
                "WHERE is_active = 1 AND phone IS NOT NULL AND phone != '' "
                "AND (role = 'validator' OR id = ?)",
                (task['supervisor_id'],)
            ).fetchall()
            for r in recipients:
                lang = r['language'] or 'en'
                messages.append((r['phone'], build_task_submitted_msg(lang, task_id, _proto_sub(lang), n_name, current_user['name'], supervisor_name=s_name, custom_template=tpl)))
        if send_group_sub:
            glang = settings.get('waha_group_lang') or 'en'
            messages.append((group_id, build_task_submitted_msg(glang, task_id, _proto_sub(glang), n_name, current_user['name'], supervisor_name=s_name, custom_template=tpl)))
        if messages:
            dispatch_whatsapp_messages(
                settings,
                messages,
                on_result=_waha_log_callback(current_user['id'], current_user['username'], current_user['role'], f'TASK_SUBMITTED #{task_id}')
            )

    consumed_ids = [c['item_id'] for c in consumptions if float(c.get('quantity', 0)) > 0]
    _notify_low_stock_if_needed(db, consumed_ids)

    return jsonify({'message': 'Task submitted for validation successfully'})

@app.route('/api/tasks/<int:task_id>/validate', methods=['POST'])
@login_required(['coordinator', 'supervisor', 'validator'])
def task_validate(task_id):
    db = get_db()
    current_user = get_current_user()
    
    task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not task:
        return jsonify({'message': 'Task not found'}), 404
        
    data = request.json or {}
    approved = data.get('approved')
    rejection_reason = data.get('rejection_reason', '')
    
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

        messages = []
        if send_indiv_val and worker_row and worker_row['phone']:
            lang = worker_row['language'] or 'en'
            msg = build_task_validated_msg(
                lang, task_id, _proto_val(lang), n_name, bool(approved), rejection_reason,
                worker_name=w_name,
                custom_approved_template=settings.get('waha_tpl_validated_approved', ''),
                custom_rejected_template=settings.get('waha_tpl_validated_rejected', ''),
            )
            messages.append((worker_row['phone'], msg))
        if send_group_val:
            glang = settings.get('waha_group_lang') or 'en'
            gmsg = build_task_validated_msg(
                glang, task_id, _proto_val(glang), n_name, bool(approved), rejection_reason,
                worker_name=w_name,
                custom_approved_template=settings.get('waha_tpl_validated_approved', ''),
                custom_rejected_template=settings.get('waha_tpl_validated_rejected', ''),
            )
            messages.append((group_id, gmsg))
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
@login_required(['coordinator'])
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
        ws.append([r['created_at'], r['username'], r['role'].capitalize(), r['action'], r['details']])
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Audit_Trail_{timestamp}.xlsx")

@app.route('/api/reports/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'])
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
            ws.append(row_vals)
        style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Sanitation_Report_{timestamp}.xlsx")

@app.route('/api/inventory/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'])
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
        is_low = i['stock'] < i['min_stock']
        ws.append([i['name'], i['category'].capitalize(), i['stock'], i['min_stock'], i['unit'],
                   "LOW STOCK ALERT" if is_low else "Optimal"])
        if is_low:
            ws.cell(row=ws.max_row, column=6).font = ALERT_FONT
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Inventory_Catalog_{timestamp}.xlsx")

@app.route('/api/inventory/logs/export', methods=['GET'])
@login_required(['coordinator', 'supervisor'])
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
        ws.append([r['created_at'], r['item_name'], abs(r['quantity']), r['unit'], r['task_id'], r['user_name'] or 'System', r['notes']])
    style_excel_table(ws, len(headers))

    timestamp = datetime.datetime.now().strftime('%Y%m%d')
    return send_workbook(wb, f"Consumption_Logs_{timestamp}.xlsx")

@app.route('/api/tasks/export', methods=['GET'])
@login_required(['coordinator', 'supervisor', 'validator'])
def export_tasks_excel():
    import openpyxl
    db = get_db()
    current_user = get_current_user()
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
        ws.append([
            r['id'], r['protocol_name'], r['node_name'], r['worker_name'],
            r['supervisor_name'], r['status'], r['start_time'] or '',
            r['end_time'] or '', r['notes'] or '', r['rejection_reason'] or ''
        ])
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


@app.route('/api/settings/waha/lock_status', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_lock_status_api():
    token = request.headers.get('Authorization', '').replace('Bearer ', '').strip()
    sess = ACTIVE_SESSIONS.get(token)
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
    data = request.json or {}
    password = data.get('password') or ''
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

    token = request.headers.get('Authorization', '').replace('Bearer ', '').strip()
    sess = ACTIVE_SESSIONS.get(token)
    if sess is not None:
        sess['waha_unlocked_until'] = datetime.datetime.now() + datetime.timedelta(minutes=15)
    log_audit(current_user['id'], current_user['username'], current_user['role'], 'WAHA_UNLOCKED', 'Unlocked WAHA parameters with admin password (15 min)')
    db.commit()
    return jsonify({'unlocked': True, 'seconds_remaining': 900, 'message': 'WAHA settings unlocked for 15 minutes'})


@app.route('/api/settings/waha/lock', methods=['POST'])
@login_required(['coordinator'], permission='waha')
def waha_lock_api():
    token = request.headers.get('Authorization', '').replace('Bearer ', '').strip()
    sess = ACTIVE_SESSIONS.get(token)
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

    data = request.json or {}
    updates = {
        'waha_enabled': bool(data.get('waha_enabled', False)),
        'waha_url': (data.get('waha_url') or 'http://localhost:3000').strip(),
        'waha_session': (data.get('waha_session') or 'default').strip(),
        'waha_default_country_code': (data.get('waha_default_country_code') or '').strip(),
        'waha_notify_assigned': bool(data.get('waha_notify_assigned', True)),
        'waha_notify_submitted': bool(data.get('waha_notify_submitted', True)),
        'waha_notify_validated': bool(data.get('waha_notify_validated', True)),
        'waha_notify_low_stock': bool(data.get('waha_notify_low_stock', True)),
        'waha_group_id': (data.get('waha_group_id') or '').strip(),
        'waha_group_lang': (data.get('waha_group_lang') or 'en').strip() if (data.get('waha_group_lang') or 'en').strip() in ('en', 'fr', 'ar') else 'en',
        'waha_group_assigned': bool(data.get('waha_group_assigned', False)),
        'waha_group_submitted': bool(data.get('waha_group_submitted', False)),
        'waha_group_validated': bool(data.get('waha_group_validated', False)),
        'waha_group_low_stock': bool(data.get('waha_group_low_stock', False)),
        'waha_tpl_assigned': data.get('waha_tpl_assigned', ''),
        'waha_tpl_submitted': data.get('waha_tpl_submitted', ''),
        'waha_tpl_validated_approved': data.get('waha_tpl_validated_approved', ''),
        'waha_tpl_validated_rejected': data.get('waha_tpl_validated_rejected', ''),
        'waha_tpl_low_stock': data.get('waha_tpl_low_stock', ''),
    }
    if data.get('clear_api_key'):
        updates['waha_api_key'] = ''
    elif data.get('waha_api_key'):
        updates['waha_api_key'] = data['waha_api_key'].strip()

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
    db = get_db()
    settings = load_waha_settings(db)
    res = start_waha_session(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/qr', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_qr_api():
    db = get_db()
    settings = load_waha_settings(db)
    res = get_waha_qr(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/groups', methods=['GET'])
@login_required(['coordinator'], permission='waha')
def waha_groups_api():
    db = get_db()
    settings = load_waha_settings(db)
    res = list_waha_groups(settings)
    return jsonify(res), (200 if res.get('ok') else 502)


@app.route('/api/settings/waha/test', methods=['POST'])
@login_required(['coordinator'], permission='waha')
def waha_test_message_api():
    db = get_db()
    current_user = get_current_user()
    data = request.json or {}
    phone = (data.get('phone') or '').strip()
    message = (data.get('message') or 'Test message from Sanitation Operations (WAHA connected).').strip()

    if not phone:
        return jsonify({'message': 'Recipient WhatsApp phone number is required'}), 400

    settings = load_waha_settings(db)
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

    data = request.json or {}
    updates = {
        'smtp_enabled': bool(data.get('smtp_enabled', False)),
        'smtp_host': (data.get('smtp_host') or 'smtp.gmail.com').strip(),
        'smtp_port': str(data.get('smtp_port') or '465').strip(),
        'smtp_email': (data.get('smtp_email') or '').strip(),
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
