#!/usr/bin/env python3
"""
reset_admin.py
--------------
Emergency offline password recovery CLI for Sanitation Coordinators.
Run directly on the local server (e.g. Debian SSH) when both Gmail and WhatsApp
are unavailable:

    python3 reset_admin.py

Security properties:
- Uses getpass (password is never echoed or stored in shell command history).
- Enforces minimum 8-character password with confirmation.
- Stores a strong PBKDF2/scrypt password hash via Werkzeug.
- Immediately invalidates all active sessions for the reset account.
- Records an ADMIN_CLI_PASSWORD_RESET entry in audit_logs.
"""
import getpass
import json
import os
import sqlite3
import sys
from werkzeug.security import generate_password_hash

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'database.db')


def main():
    if not os.path.exists(DB_PATH):
        print(f'Error: database not found at {DB_PATH}')
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        coords = conn.execute(
            "SELECT id, username, name, email, is_active FROM users WHERE role = 'coordinator' ORDER BY id ASC"
        ).fetchall()
        if not coords:
            print('No coordinator accounts found in database.')
            sys.exit(1)

        print('\n=== Emergency Coordinator Password Reset (Local Server CLI) ===')
        print('Coordinator accounts:')
        for c in coords:
            status = 'active' if c['is_active'] else 'inactive'
            email = c['email'] or 'no email'
            print(f"  - {c['username']} ({c['name']}, {email}, {status})")

        default_user = coords[0]['username']
        username = input(f'\nCoordinator username [{default_user}]: ').strip() or default_user

        user = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND role = 'coordinator'",
            (username,),
        ).fetchone()
        if not user:
            print(f'Error: coordinator "{username}" not found.')
            sys.exit(1)

        while True:
            pwd1 = getpass.getpass('New password (min 8 characters): ')
            if len(pwd1) < 8:
                print('Password must be at least 8 characters long.')
                continue
            pwd2 = getpass.getpass('Confirm new password: ')
            if pwd1 != pwd2:
                print('Passwords do not match. Try again.')
                continue
            break

        hashed = generate_password_hash(pwd1)
        conn.execute(
            "UPDATE users SET password = ?, is_active = 1, is_approved = 1, "
            "reset_code = NULL, reset_code_expires = NULL, reset_requested = 0, "
            "reset_attempts = 0, failed_attempts = 0, locked_until = NULL WHERE id = ?",
            (hashed, user['id']),
        )
        # Revoke all existing sessions for this coordinator
        for srow in conn.execute("SELECT token, user_json FROM sessions").fetchall():
            try:
                if json.loads(srow['user_json']).get('id') == user['id']:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (srow['token'],))
            except Exception:
                pass
        conn.execute(
            "INSERT INTO audit_logs (user_id, username, role, action, details) VALUES (?, ?, ?, ?, ?)",
            (user['id'], user['username'], 'coordinator', 'ADMIN_CLI_PASSWORD_RESET',
             'Coordinator password reset via local server CLI (reset_admin.py); all sessions revoked'),
        )
        conn.commit()
        print(f"\nSuccess: password updated for '{user['username']}' and all active sessions revoked.")
    finally:
        conn.close()


if __name__ == '__main__':
    main()
