import os
import sys
import base64
import tempfile
import unittest
import json
import sqlite3
import datetime
from app import app, DATABASE, ACTIVE_SESSIONS, generate_password_hash
from app import limiter

class SanitationSystemTestCase(unittest.TestCase):
    def setUp(self):
        # Configure app for testing
        app.config['TESTING'] = True
        app.config['RATELIMIT_ENABLED'] = False  # Disable rate limiting during tests
        limiter.enabled = False
        self.client = app.test_client()
        
        # Override database to use a temporary file
        self.db_fd, self.db_path = tempfile.mkstemp()
        import app as app_module
        app_module.DATABASE = self.db_path
        
        # Initialize database schema and seeds
        with app.app_context():
            db = sqlite3.connect(self.db_path)
            db.row_factory = sqlite3.Row
            with open('schema.sql', 'r', encoding='utf-8') as f:
                db.executescript(f.read())
            db.commit()
            
            # Auto hash seeds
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
            db.close()
            
    def tearDown(self):
        ACTIVE_SESSIONS.clear()
        import gc
        gc.collect()
        try:
            os.close(self.db_fd)
        except OSError:
            pass
        try:
            os.unlink(self.db_path)
        except PermissionError:
            pass
        
    def test_login_credentials(self):
        response = self.client.post('/api/auth/login', json={
            'username': 'Admin',
            'password': 'Admin2026'
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', data)
        self.assertEqual(data['user']['username'], 'Admin')
        self.assertEqual(data['user']['role'], 'coordinator')
        
    def test_login_worker_credentials(self):
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'password'
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', data)
        self.assertEqual(data['user']['username'], 'worker1')
        self.assertEqual(data['user']['role'], 'worker')
        
    def test_register_supervisor_pending(self):
        response = self.client.post('/api/auth/register', json={
            'username': 'supervisor_new',
            'password': 'password123',
            'name': 'New Supervisor',
            'role': 'supervisor'
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['pending_approval'])
        
    def test_worker_password_recovery(self):
        # 1. Submit reset request
        response = self.client.post('/api/auth/request_reset', json={
            'username': 'worker1',
            'name': 'Waleed Worker'
        })
        self.assertEqual(response.status_code, 200)

        # Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        admin_token = json.loads(resp.data)['token']
        
        # 2. Verify reset_requested is 1 in user list
        users_resp = self.client.get('/api/users', headers={'Authorization': f'Bearer {admin_token}'})
        users = json.loads(users_resp.data)
        worker_user = next(u for u in users if u['username'] == 'worker1')
        self.assertEqual(worker_user['reset_requested'], 1)

        # 3. Coordinator generates reset code for worker1 (id=3)
        response = self.client.post('/api/users/3/reset_code', headers={'Authorization': f'Bearer {admin_token}'})
        self.assertEqual(response.status_code, 200)
        reset_code_worker = json.loads(response.data)['reset_code']

        # 4. Verify reset_requested is back to 0
        users_resp = self.client.get('/api/users', headers={'Authorization': f'Bearer {admin_token}'})
        users = json.loads(users_resp.data)
        worker_user = next(u for u in users if u['username'] == 'worker1')
        self.assertEqual(worker_user['reset_requested'], 0)

        # 5. Successful recovery verification for worker using the reset code
        response = self.client.post('/api/auth/recover', json={
            'username': 'worker1',
            'name': 'Waleed Worker',
            'reset_code': reset_code_worker
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['role'], 'worker')
        self.assertTrue(data['requires_reset'])

        # 6. Reset worker password
        response = self.client.post('/api/auth/reset_password', json={
            'username': 'worker1',
            'name': 'Waleed Worker',
            'reset_code': reset_code_worker,
            'new_password': 'newworkerpass123'
        })
        self.assertEqual(response.status_code, 200)

        # 7. Verify standard login with the new password
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'newworkerpass123'
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', data)
        
    def test_supervisor_password_reset(self):
        # Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        admin_token = json.loads(resp.data)['token']
        
        # Coordinator generates reset code for supervisor1 (id=2)
        response = self.client.post('/api/users/2/reset_code', headers={'Authorization': f'Bearer {admin_token}'})
        self.assertEqual(response.status_code, 200)
        reset_code_sup = json.loads(response.data)['reset_code']

        # 1. Verify identity requires password reset
        response = self.client.post('/api/auth/recover', json={
            'username': 'supervisor1',
            'name': 'Sarah Supervisor',
            'reset_code': reset_code_sup
        })
        data = json.loads(response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['status'], 'success')
        self.assertTrue(data['requires_reset'])
        
        # 2. Reset the password using the reset code
        response = self.client.post('/api/auth/reset_password', json={
            'username': 'supervisor1',
            'name': 'Sarah Supervisor',
            'reset_code': reset_code_sup,
            'new_password': 'newpassword123'
        })
        self.assertEqual(response.status_code, 200)
        
        # 3. Test standard login with the new password
        login_response = self.client.post('/api/auth/login', json={
            'username': 'supervisor1',
            'password': 'newpassword123'
        })
        self.assertEqual(login_response.status_code, 200)
        
    def test_recovery_invalid_user(self):
        # 1. Invalid username/name combination
        response = self.client.post('/api/auth/recover', json={
            'username': 'worker1',
            'name': 'Wrong Name',
            'reset_code': '123456'
        })
        self.assertEqual(response.status_code, 404)
        
        # 2. Missing parameter
        response = self.client.post('/api/auth/recover', json={
            'username': 'worker1'
        })
        self.assertEqual(response.status_code, 400)

    def test_generate_reset_code_unauthorized(self):
        # Login as supervisor
        resp = self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'})
        sup_token = json.loads(resp.data)['token']
        
        # Supervisor tries to generate reset code for worker1 (id=3)
        response = self.client.post('/api/users/3/reset_code', headers={'Authorization': f'Bearer {sup_token}'})
        self.assertEqual(response.status_code, 403)

    def test_task_workflow_and_consumption(self):
        # 1. Login as supervisor
        resp = self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'})
        sup_token = json.loads(resp.data)['token']
        
        # 2. Login as worker using credentials
        resp = self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'})
        work_token = json.loads(resp.data)['token']
        
        # 3. Login as validator
        resp = self.client.post('/api/auth/login', json={'username': 'validator1', 'password': 'password'})
        val_token = json.loads(resp.data)['token']
        
        # 4. Supervisor creates task
        # node_id = 6 (Grading Machine 01), protocol_id = 1 (Daily Alcohol Sanitization), worker_id = 3 (Waleed Worker)
        resp = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'node_id': 6,
            'protocol_id': 1,
            'worker_id': 3
        })
        self.assertEqual(resp.status_code, 200)
        
        # Get tasks list for worker
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {work_token}'})
        tasks = json.loads(resp.data)
        self.assertEqual(len(tasks), 1)
        task_id = tasks[0]['id']
        self.assertEqual(tasks[0]['status'], 'assigned')
        
        # 5. Worker accepts task
        resp = self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={
            'status': 'accepted'
        })
        self.assertEqual(resp.status_code, 200)
        
        # 6. Worker starts task
        resp = self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={
            'status': 'in_progress'
        })
        self.assertEqual(resp.status_code, 200)
        
        # Check starting inventory of Alcohol (item 1 = 120.0 L)
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        item = db.execute("SELECT * FROM inventory WHERE id = 1").fetchone()
        start_stock = item['stock']
        self.assertEqual(start_stock, 120.0)
        
        # 7. Worker submits task (consumes 1.5 L of Alcohol item 1)
        dummy_photo = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        resp = self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {work_token}'}, json={
            'notes': 'Completed with no issues',
            'photo_before': dummy_photo,
            'photo_after': dummy_photo,
            'consumptions': [{'item_id': 1, 'quantity': 1.5}]
        })
        self.assertEqual(resp.status_code, 200)
        
        # Check stock deduction
        item = db.execute("SELECT * FROM inventory WHERE id = 1").fetchone()
        self.assertEqual(item['stock'], start_stock - 1.5)
        
        # Verify log entry in inventory_logs
        log = db.execute("SELECT * FROM inventory_logs WHERE task_id = ?", (task_id,)).fetchone()
        self.assertIsNotNone(log)
        self.assertEqual(log['quantity'], -1.5)
        
        # 8. Validator rejects task
        resp = self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {val_token}'}, json={
            'approved': False,
            'rejection_reason': 'Surfaces still dusty'
        })
        self.assertEqual(resp.status_code, 200)
        
        # Worker sees rejected status
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {work_token}'})
        tasks = json.loads(resp.data)
        self.assertEqual(tasks[0]['status'], 'rejected')
        self.assertEqual(tasks[0]['rejection_reason'], 'Surfaces still dusty')
        
        # 9. Worker restarts and completes task again
        resp = self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={'status': 'accepted'})
        resp = self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={'status': 'in_progress'})
        
        # Submit again, consuming 0.5 L of alcohol
        resp = self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {work_token}'}, json={
            'notes': 'Re-cleaned thoroughly',
            'photo_before': dummy_photo,
            'photo_after': dummy_photo,
            'consumptions': [{'item_id': 1, 'quantity': 0.5}]
        })
        
        # Check total remaining stock: 120.0 - 1.5 (first run) - 0.5 (second run) = 118.0 L
        item = db.execute("SELECT * FROM inventory WHERE id = 1").fetchone()
        self.assertEqual(item['stock'], 118.0)
        db.close()
        
        # 10. Login as Coordinator to validate task
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        coord_token = json.loads(resp.data)['token']
        
        # 10. Coordinator approves task
        resp = self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {coord_token}'}, json={
            'approved': True
        })
        self.assertEqual(resp.status_code, 200)
        
        # Confirm completed status
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {work_token}'})
        tasks = json.loads(resp.data)
        self.assertEqual(tasks[0]['status'], 'completed')
        self.assertIsNone(tasks[0]['rejection_reason'])

    def test_supervisor_inventory_crud(self):
        # 1. Login as supervisor
        resp = self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'})
        sup_token = json.loads(resp.data)['token']
        
        # 2. Supervisor creates new inventory item
        resp = self.client.post('/api/inventory', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'name': 'Supervisor Soap',
            'category': 'chemical',
            'stock': 100.0,
            'min_stock': 10.0,
            'unit': 'L'
        })
        self.assertEqual(resp.status_code, 200)
        
        # 3. Check item was created
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        item = db.execute("SELECT * FROM inventory WHERE name = 'Supervisor Soap'").fetchone()
        self.assertIsNotNone(item)
        item_id = item['id']
        self.assertEqual(item['stock'], 100.0)
        
        # 4. Supervisor updates inventory item
        resp = self.client.put(f'/api/inventory/{item_id}', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'name': 'Supervisor Soap v2',
            'category': 'chemical',
            'min_stock': 15.0,
            'unit': 'L'
        })
        self.assertEqual(resp.status_code, 200)
        
        # 5. Supervisor adjusts stock
        resp = self.client.post(f'/api/inventory/{item_id}/adjust', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'quantity': 50.0,
            'notes': 'Restocked by supervisor'
        })
        self.assertEqual(resp.status_code, 200)
        
        # 6. Verify stock level: 100.0 + 50.0 = 150.0
        item = db.execute("SELECT * FROM inventory WHERE id = ?", (item_id,)).fetchone()
        self.assertEqual(item['stock'], 150.0)
        db.close()

    def test_manual_backup(self):
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Trigger backup
        resp = self.client.post('/api/backup', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp.status_code, 200)

    def test_coordinator_user_update(self):
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        coord_token = json.loads(resp.data)['token']
        
        # 2. Update worker1's password and name
        # worker1 is user ID 3
        resp = self.client.put('/api/users/3', headers={'Authorization': f'Bearer {coord_token}'}, json={
            'name': 'Waleed Worker Updated',
            'role': 'worker',
            'password': 'newpassword123'
        })
        self.assertEqual(resp.status_code, 200)
        
        # 3. Verify worker1 can log in with new password
        resp = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'newpassword123'
        })
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data['user']['name'], 'Waleed Worker Updated')

    def test_self_profile_update(self):
        # 1. Login as worker1
        resp = self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'})
        token = json.loads(resp.data)['token']
        
        # 2. Update self details (name, password, dummy base64 avatar)
        dummy_avatar = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        resp = self.client.put('/api/users/profile', headers={'Authorization': f'Bearer {token}'}, json={
            'name': 'Waleed Self Updated',
            'password': 'selfnewpassword123',
            'profile_image': dummy_avatar
        })
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data['user']['name'], 'Waleed Self Updated')
        self.assertIsNotNone(data['user']['profile_image'])
        avatar_filename = data['user']['profile_image']
        # New format: YYYY/MM/profile_avatar_<token>.png (dated subdirectory)
        self.assertIn('profile_avatar_', avatar_filename)
        self.assertTrue(avatar_filename.endswith('.png') or avatar_filename.endswith('.jpg'))

        # Check avatar file exists in static/uploads/<dated path>
        avatar_path = os.path.join('static/uploads', avatar_filename)
        self.assertTrue(os.path.exists(avatar_path))

        # Cleanup created avatar file
        try:
            os.remove(avatar_path)
        except OSError:
            pass
            
        # 3. Verify worker1 can log in with new password
        resp2 = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'selfnewpassword123'
        })
        self.assertEqual(resp2.status_code, 200)
        data2 = json.loads(resp2.data)
        self.assertEqual(data2['user']['profile_image'], avatar_filename)

    def test_audit_log_filters(self):
        import datetime
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Fetch audit logs filtered by username 'admin'
        resp = self.client.get('/api/audit', headers={'Authorization': f'Bearer {token}'}, query_string={
            'username': 'Admin'
        })
        self.assertEqual(resp.status_code, 200)
        logs = json.loads(resp.data)
        self.assertTrue(len(logs) > 0)
        self.assertEqual(logs[0]['username'], 'Admin')
        
        # Test with date range filters
        today = datetime.datetime.now().strftime('%Y-%m-%d')
        resp_date = self.client.get('/api/audit', headers={'Authorization': f'Bearer {token}'}, query_string={
            'start_date': today,
            'end_date': today
        })
        self.assertEqual(resp_date.status_code, 200)
        logs_date = json.loads(resp_date.data)
        self.assertTrue(len(logs_date) > 0)

    def test_export_reports_excel(self):
        import io
        import openpyxl
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Call export endpoint using header
        resp_header = self.client.get('/api/reports/export', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp_header.status_code, 200)
        self.assertEqual(resp_header.mimetype, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        
        # Verify sheets inside the workbook
        wb = openpyxl.load_workbook(io.BytesIO(resp_header.data))
        self.assertEqual(len(wb.sheetnames), 4)
        self.assertIn("Overview", wb.sheetnames)
        self.assertIn("Worker Performance", wb.sheetnames)
        self.assertIn("Machine Performance", wb.sheetnames)
        self.assertIn("Supervisor Activity", wb.sheetnames)

    def test_export_inventory_catalog(self):
        import io
        import openpyxl
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        resp_export = self.client.get('/api/inventory/export', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp_export.status_code, 200)
        self.assertEqual(resp_export.mimetype, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        
        wb = openpyxl.load_workbook(io.BytesIO(resp_export.data))
        self.assertEqual(wb.sheetnames, ["Inventory Catalog"])
        ws = wb.active
        # Check headers
        headers = [ws.cell(row=1, column=col).value for col in range(1, 7)]
        self.assertEqual(headers, ["Product Name", "Category", "Current Stock", "Alert Threshold", "Unit", "Status"])

    def test_export_consumption_logs(self):
        import io
        import openpyxl
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Test export without filters
        resp_export = self.client.get('/api/inventory/logs/export', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp_export.status_code, 200)
        
        wb = openpyxl.load_workbook(io.BytesIO(resp_export.data))
        self.assertEqual(wb.sheetnames, ["Consumption Logs"])
        ws = wb.active
        headers = [ws.cell(row=1, column=col).value for col in range(1, 8)]
        self.assertEqual(headers, ["Timestamp", "Product Name", "Quantity Consumed", "Unit", "Task ID", "Logged By", "Notes"])
        
        # 3. Test with filters
        resp_filtered = self.client.get('/api/inventory/logs/export', headers={'Authorization': f'Bearer {token}'}, query_string={
            'username': 'non_existent_user'
        })
        self.assertEqual(resp_filtered.status_code, 200)
        wb_filt = openpyxl.load_workbook(io.BytesIO(resp_filtered.data))
        ws_filt = wb_filt.active
        self.assertEqual(ws_filt.max_row, 1) # Header only, no matching logs

    def test_export_audit_trail(self):
        import io
        import openpyxl
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Test export without filters
        resp_export = self.client.get('/api/audit/export', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp_export.status_code, 200)
        self.assertEqual(resp_export.mimetype, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        
        wb = openpyxl.load_workbook(io.BytesIO(resp_export.data))
        self.assertEqual(wb.sheetnames, ["Audit Trail"])
        ws = wb.active
        headers = [ws.cell(row=1, column=col).value for col in range(1, 6)]
        self.assertEqual(headers, ["Timestamp", "Actor", "Role", "Action Code", "Details"])
        
        # 3. Test with username filter
        resp_filtered = self.client.get('/api/audit/export', headers={'Authorization': f'Bearer {token}'}, query_string={
            'username': 'Admin'
        })
        self.assertEqual(resp_filtered.status_code, 200)
        wb_filt = openpyxl.load_workbook(io.BytesIO(resp_filtered.data))
        ws_filt = wb_filt.active
        self.assertTrue(ws_filt.max_row > 1)
        # Ensure all rows (except header) have 'Admin' as the actor (column 2)
        for row in range(2, ws_filt.max_row + 1):
            self.assertEqual(ws_filt.cell(row=row, column=2).value, 'Admin')

    def test_supervisor_validation(self):
        # 1. Login as supervisor
        resp = self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'})
        sup_token = json.loads(resp.data)['token']
        
        # 2. Login as worker
        resp = self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'})
        work_token = json.loads(resp.data)['token']
        
        # 3. Supervisor creates task
        resp = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'node_id': 6,
            'protocol_id': 1,
            'worker_id': 3
        })
        self.assertEqual(resp.status_code, 200)
        
        # Get tasks list
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {work_token}'})
        tasks = json.loads(resp.data)
        task_id = tasks[0]['id']
        
        # 4. Worker accepts, starts and completes task
        self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={'status': 'accepted'})
        self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {work_token}'}, json={'status': 'in_progress'})
        dummy_photo = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {work_token}'}, json={
            'notes': 'Done',
            'photo_before': dummy_photo,
            'photo_after': dummy_photo,
            'consumptions': []
        })
        
        # 5. Supervisor validates (rejects) task
        resp = self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {sup_token}'}, json={
            'approved': False,
            'rejection_reason': 'Please redo'
        })
        self.assertEqual(resp.status_code, 200)
        
        # Verify status is rejected
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {work_token}'})
        tasks = json.loads(resp.data)
        self.assertEqual(tasks[0]['status'], 'rejected')

    def test_account_lockout(self):
        # 1. Fire 4 failed logins - should not lock
        for _ in range(4):
            response = self.client.post('/api/auth/login', json={
                'username': 'worker1',
                'password': 'wrongpassword'
            })
            self.assertEqual(response.status_code, 401)
            
        # 2. Fire 5th failed login - should lock and return 403
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'wrongpassword'
        })
        self.assertEqual(response.status_code, 403)
        self.assertIn('locked', json.loads(response.data)['message'])
        
        # 3. Fire a correct login attempt - should still fail because of lockout (returns 403)
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'password'
        })
        self.assertEqual(response.status_code, 403)
        self.assertIn('locked', json.loads(response.data)['message'])

    def test_session_inactivity_timeout(self):
        import datetime
        # 1. Login to get token
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'password'
        })
        self.assertEqual(response.status_code, 200)
        token = json.loads(response.data)['token']
        
        # 2. Verify token works
        response = self.client.get('/api/inventory', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 200)
        
        # 3. Manually backdate last_activity by 16 minutes (960 seconds) in ACTIVE_SESSIONS
        from app import ACTIVE_SESSIONS
        ACTIVE_SESSIONS[token]['last_activity'] = datetime.datetime.now() - datetime.timedelta(minutes=16)

        # 4. Verify request now returns 401 due to session timeout
        response = self.client.get('/api/inventory', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 401)

    def test_session_max_age(self):
        """Sessions older than 8 hours (absolute max) must be rejected regardless of activity."""
        # 1. Login
        response = self.client.post('/api/auth/login', json={
            'username': 'worker1',
            'password': 'password'
        })
        self.assertEqual(response.status_code, 200)
        token = json.loads(response.data)['token']

        # 2. Verify token works
        response = self.client.get('/api/inventory', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 200)

        # 3. Backdate created_at to 9 hours ago (simulating a stale session)
        ACTIVE_SESSIONS[token]['created_at'] = datetime.datetime.now() - datetime.timedelta(hours=9)
        # Also refresh last_activity so inactivity timeout doesn't fire first
        ACTIVE_SESSIONS[token]['last_activity'] = datetime.datetime.now()

        # 4. Request must now return 401 due to absolute max-age
        response = self.client.get('/api/inventory', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 401)

    def test_security_headers(self):
        """All API responses must include hardened HTTP security headers."""
        response = self.client.post('/api/auth/login', json={
            'username': 'Admin',
            'password': 'Admin2026'
        })
        self.assertEqual(response.status_code, 200)

        # Verify all required security headers are present
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
        self.assertIn('1', response.headers.get('X-XSS-Protection', ''))
        self.assertIsNotNone(response.headers.get('Content-Security-Policy'))
        self.assertIsNotNone(response.headers.get('Referrer-Policy'))

    def test_upload_security(self):
        """Image upload must reject non-image files and files exceeding 5 MB."""
        from utils.image_utils import save_base64_image, MAX_IMAGE_BYTES

        # --- Test 1: Oversized image (>5 MB) must be rejected ---
        # Create a fake oversized payload (all-zero bytes, >5 MB)
        oversized_data = b'\x89PNG\r\n\x1a\n' + b'\x00' * (MAX_IMAGE_BYTES + 1)
        oversized_b64 = 'data:image/png;base64,' + base64.b64encode(oversized_data).decode()
        result = save_base64_image(oversized_b64, 'test')
        self.assertIsNone(result, 'Oversized image should be rejected')

        # --- Test 2: Non-image file (fake exe) must be rejected ---
        fake_exe = b'MZ\x90\x00' + b'\x00' * 100  # DOS MZ header
        fake_exe_b64 = 'data:application/octet-stream;base64,' + base64.b64encode(fake_exe).decode()
        result = save_base64_image(fake_exe_b64, 'test')
        self.assertIsNone(result, 'Non-image file should be rejected')

        # --- Test 3: Valid small PNG must succeed ---
        # Minimal valid 1x1 PNG
        minimal_png = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f'
            b'\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        valid_b64 = 'data:image/png;base64,' + base64.b64encode(minimal_png).decode()
        result = save_base64_image(valid_b64, 'test')
        self.assertIsNotNone(result, 'Valid PNG should be accepted')
        self.assertTrue(result.endswith('.png'), 'Saved file should have .png extension')

    def test_tasks_enhanced_operations(self):
        """Test task creation with location photo, task editing, and task deleting."""
        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']
        
        # 2. Login as worker
        resp_worker = self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'})
        worker_token = json.loads(resp_worker.data)['token']
        
        # 3. Valid base64 PNG
        minimal_png = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f'
            b'\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        location_photo_b64 = 'data:image/png;base64,' + base64.b64encode(minimal_png).decode()
        
        # Create task with location photo (protocol=1, worker=3, node=6)
        resp = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {token}'}, json={
            'node_id': 6,
            'protocol_id': 1,
            'worker_id': 3,
            'photo_location': location_photo_b64
        })
        self.assertEqual(resp.status_code, 200)
        
        # 4. Worker GET lists task and retrieves hydrated protocol description and required materials
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_token}'})
        tasks = json.loads(resp.data)
        self.assertTrue(len(tasks) >= 1)
        task = next(t for t in tasks if t['worker_id'] == 3)
        self.assertIsNotNone(task['photo_location'])
        self.assertIn('protocol_requirements', task)
        self.assertIn('protocol_duration', task)
        task_id = task['id']
        
        # 5. Coordinator PUT edit task
        resp = self.client.put(f'/api/tasks/{task_id}', headers={'Authorization': f'Bearer {token}'}, json={
            'node_id': 5,
            'protocol_id': 1,
            'worker_id': 3,
            'status': 'accepted',
            'notes': 'Location details edited'
        })
        self.assertEqual(resp.status_code, 200)
        
        # Verify changes
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_token}'})
        tasks = json.loads(resp.data)
        task = next(t for t in tasks if t['id'] == task_id)
        self.assertEqual(task['node_id'], 5)
        self.assertEqual(task['status'], 'accepted')
        self.assertEqual(task['notes'], 'Location details edited')
        
        # 6. Coordinator DELETE task
        resp = self.client.delete(f'/api/tasks/{task_id}', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp.status_code, 200)
        
        # Verify deleted
        resp = self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_token}'})
        tasks = json.loads(resp.data)
        task_ids = [t['id'] for t in tasks]
        self.assertNotIn(task_id, task_ids)

    def test_export_tasks(self):
        """Coordinator can export all tasks as an Excel file via /api/tasks/export."""
        import io
        import openpyxl

        # 1. Login as coordinator
        resp = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'})
        token = json.loads(resp.data)['token']

        # 2. Call tasks export endpoint
        resp_export = self.client.get('/api/tasks/export', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(resp_export.status_code, 200)
        self.assertEqual(
            resp_export.mimetype,
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

        # 3. Verify workbook structure
        wb = openpyxl.load_workbook(io.BytesIO(resp_export.data))
        self.assertIn('Sanitation Tasks', wb.sheetnames)
        ws = wb['Sanitation Tasks']
        headers = [ws.cell(row=1, column=col).value for col in range(1, 11)]
        self.assertEqual(headers, [
            'Task ID', 'Protocol', 'Area/Machine', 'Worker',
            'Supervisor', 'Status', 'Start Time', 'End Time',
            'Notes', 'Rejection Reason'
        ])

        # 4. Worker cannot access the export endpoint (forbidden)
        resp_worker = self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'})
        worker_token = json.loads(resp_worker.data)['token']
        resp_denied = self.client.get('/api/tasks/export', headers={'Authorization': f'Bearer {worker_token}'})
        self.assertEqual(resp_denied.status_code, 403)

    def test_waha_settings_and_notifications(self):
        """Test WAHA settings RBAC, chatId formatting, user phone, and event dispatches."""
        from unittest.mock import patch
        from utils.waha_service import format_chat_id

        self.assertEqual(format_chat_id('+212 6 12-34-56-78'), '212612345678@c.us')
        self.assertEqual(format_chat_id('00212612345678'), '212612345678@c.us')
        self.assertEqual(format_chat_id('120363000@g.us'), '120363000@g.us')
        self.assertEqual(format_chat_id(''), '')

        # Login as coordinator and worker
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        self.assertEqual(
            self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'}).status_code,
            200
        )
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # Worker is forbidden from WAHA settings
        self.assertEqual(
            self.client.get('/api/settings/waha', headers={'Authorization': f'Bearer {worker_tok}'}).status_code,
            403
        )

        # Coordinator unlocks WAHA then configures WAHA settings
        unlock_resp = self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'})
        self.assertEqual(unlock_resp.status_code, 200)
        resp = self.client.put('/api/settings/waha', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'waha_enabled': True,
            'waha_url': 'http://localhost:3000',
            'waha_session': 'default',
            'waha_api_key': 'secret-key-123',
            'waha_notify_assigned': True,
            'waha_notify_submitted': True,
            'waha_notify_validated': True,
            'waha_notify_low_stock': True,
        })
        self.assertEqual(resp.status_code, 200)
        cfg = json.loads(resp.data)
        self.assertTrue(cfg['waha_enabled'])
        self.assertTrue(cfg['has_api_key'])
        self.assertNotIn('waha_api_key', cfg)

        # Save phone numbers on Admin (id=1), worker1 (id=3), and validator1 (id=4)
        for uid, phone in [(1, '+212600000001'), (3, '+212600000003'), (4, '+212600000004')]:
            r = self.client.put(f'/api/users/{uid}', headers={'Authorization': f'Bearer {admin_tok}'}, json={'phone': phone})
            self.assertEqual(r.status_code, 200)

        # Test message endpoint calls send_whatsapp_text
        with patch('app.send_whatsapp_text', return_value=(True, 'Message sent')) as mock_send:
            r = self.client.post('/api/settings/waha/test', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'phone': '+212600000001',
                'message': 'Hello WAHA'
            })
            self.assertEqual(r.status_code, 200)
            mock_send.assert_called_once()

        # Task assignment, submission, validation, and low-stock adjustment dispatch WAHA messages
        with patch('app.dispatch_whatsapp_messages') as mock_dispatch:
            # 1. Assign task -> worker1
            r = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'node_id': 6, 'protocol_id': 1, 'worker_id': 3
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            sent_assigned = mock_dispatch.call_args[0][1]
            self.assertEqual(sent_assigned[0][0], '+212600000003')

            tasks = json.loads(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_tok}'}).data)
            task_id = tasks[0]['id']

            # 2. Submit task -> validator1 + supervisor/coordinator
            self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'accepted'})
            self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'in_progress'})
            mock_dispatch.reset_mock()
            r = self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
                'notes': 'Done',
                'consumptions': [{'item_id': 1, 'quantity': 100.0}]  # drops stock from 120 to 20 <= min_stock 30
            })
            self.assertEqual(r.status_code, 200)
            # 1 call for task submitted + 1 call for low stock alert
            self.assertEqual(mock_dispatch.call_count, 2)

            # 3. Reject task -> worker1 receives rejection reason
            mock_dispatch.reset_mock()
            r = self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'approved': False,
                'rejection_reason': 'Needs second rinse'
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            sent_val = mock_dispatch.call_args[0][1]
            self.assertEqual(sent_val[0][0], '+212600000003')
            self.assertIn('Needs second rinse', sent_val[0][1])

    def test_waha_local_phone_templates_and_logs(self):
        """Local numbers normalize with default country code, custom templates render, and delivery logs are queryable."""
        from unittest.mock import patch
        from utils.waha_service import format_chat_id, build_task_assigned_msg

        # Local number starting with 0 gets default country code
        self.assertEqual(format_chat_id('0612345678', '212'), '212612345678@c.us')
        self.assertEqual(format_chat_id('+212 6 12 34 56 78', '212'), '212612345678@c.us')

        # Custom template substitution
        custom_msg = build_task_assigned_msg(
            'en', 42, 'Deep Clean', 'Line 1',
            worker_name='Ali', supervisor_name='Sara',
            custom_template='Hi {worker}, clean {machine} ({protocol}) [#{task_id}] - {supervisor}'
        )
        self.assertEqual(custom_msg, 'Hi Ali, clean Line 1 (Deep Clean) [#42] - Sara')

        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        self.assertEqual(
            self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'}).status_code,
            200
        )

        # Save default country code & custom template via API
        r = self.client.put('/api/settings/waha', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'waha_enabled': True,
            'waha_default_country_code': '212',
            'waha_tpl_assigned': 'CUSTOM #{task_id}: {machine} -> {worker}'
        })
        self.assertEqual(r.status_code, 200)
        cfg = json.loads(r.data)
        self.assertEqual(cfg['waha_default_country_code'], '212')
        self.assertEqual(cfg['waha_tpl_assigned'], 'CUSTOM #{task_id}: {machine} -> {worker}')

        # Set a local phone number on worker1 (id=3)
        self.client.put('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}, json={'phone': '0611223344'})

        with patch('app.dispatch_whatsapp_messages') as mock_dispatch:
            r = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'node_id': 6, 'protocol_id': 1, 'worker_id': 3
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            msg_text = mock_dispatch.call_args[0][1][0][1]
            self.assertTrue(msg_text.startswith('CUSTOM #'))

        # Trigger a WAHA_SKIPPED log by assigning to a user without phone (supervisor1 id=2)
        with patch('app.dispatch_whatsapp_messages') as mock_dispatch:
            r = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'node_id': 6, 'protocol_id': 1, 'worker_id': 2
            })
            self.assertEqual(r.status_code, 200)

        logs_resp = self.client.get('/api/settings/waha/logs', headers={'Authorization': f'Bearer {admin_tok}'})
        self.assertEqual(logs_resp.status_code, 200)
        logs = json.loads(logs_resp.data)
        self.assertTrue(any(l['action'] == 'WAHA_SKIPPED' for l in logs))

    def test_flexible_supervisor_assignment_and_execution(self):
        """Supervisors can be assigned to execute tasks AND assigned as the supervising manager."""
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        sup_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'}).data)['token']

        # Supervisor can list users to populate assignee/supervisor dropdowns
        users_resp = self.client.get('/api/users', headers={'Authorization': f'Bearer {sup_tok}'})
        self.assertEqual(users_resp.status_code, 200)

        # Coordinator assigns a task TO supervisor1 (id=2) to execute, with Admin (id=1) as supervisor
        r = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'node_id': 6, 'protocol_id': 1, 'worker_id': 2, 'supervisor_id': 1
        })
        self.assertEqual(r.status_code, 200)

        tasks = json.loads(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {sup_tok}'}).data)
        sup_task = next(t for t in tasks if t['worker_id'] == 2)
        self.assertEqual(sup_task['supervisor_id'], 1)
        tid = sup_task['id']

        # Supervisor executes the assigned task: accept -> start -> submit
        self.assertEqual(
            self.client.post(f'/api/tasks/{tid}/status', headers={'Authorization': f'Bearer {sup_tok}'}, json={'status': 'accepted'}).status_code,
            200
        )
        self.assertEqual(
            self.client.post(f'/api/tasks/{tid}/status', headers={'Authorization': f'Bearer {sup_tok}'}, json={'status': 'in_progress'}).status_code,
            200
        )
        self.assertEqual(
            self.client.post(f'/api/tasks/{tid}/submit', headers={'Authorization': f'Bearer {sup_tok}'}, json={'notes': 'Completed by supervisor'}).status_code,
            200
        )

    def test_waha_group_routing_and_listing(self):
        """WhatsApp Group ID can be configured, listed via /api/settings/waha/groups, and receives group-only events."""
        from unittest.mock import patch

        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        self.assertEqual(
            self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'}).status_code,
            200
        )
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']
        group_jid = '120363999888777666@g.us'

        # List groups endpoint delegates to list_waha_groups
        with patch('app.list_waha_groups', return_value={'ok': True, 'groups': [{'id': group_jid, 'name': 'Sanitation Team'}], 'message': 'Loaded 1'}):
            g_resp = self.client.get('/api/settings/waha/groups', headers={'Authorization': f'Bearer {admin_tok}'})
            self.assertEqual(g_resp.status_code, 200)
            self.assertEqual(json.loads(g_resp.data)['groups'][0]['id'], group_jid)

        # Configure GROUP-ONLY notifications (individual notifications OFF, group notifications ON)
        cfg_resp = self.client.put('/api/settings/waha', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'waha_enabled': True,
            'waha_notify_assigned': False,
            'waha_notify_submitted': False,
            'waha_notify_validated': False,
            'waha_notify_low_stock': False,
            'waha_group_id': group_jid,
            'waha_group_lang': 'en',
            'waha_group_assigned': True,
            'waha_group_submitted': True,
            'waha_group_validated': True,
            'waha_group_low_stock': True,
        })
        self.assertEqual(cfg_resp.status_code, 200)
        cfg = json.loads(cfg_resp.data)
        self.assertEqual(cfg['waha_group_id'], group_jid)
        self.assertTrue(cfg['waha_group_assigned'])

        with patch('app.dispatch_whatsapp_messages') as mock_dispatch:
            # 1. Task assigned -> group receives it even when individual notify is off
            r = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'node_id': 6, 'protocol_id': 1, 'worker_id': 3
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            self.assertEqual(mock_dispatch.call_args[0][1][0][0], group_jid)

            tasks = json.loads(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_tok}'}).data)
            tid = tasks[0]['id']
            self.client.post(f'/api/tasks/{tid}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'accepted'})
            self.client.post(f'/api/tasks/{tid}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'in_progress'})

            # 2. Task submitted + low stock -> group receives both
            mock_dispatch.reset_mock()
            r = self.client.post(f'/api/tasks/{tid}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
                'notes': 'Group check',
                'consumptions': [{'item_id': 1, 'quantity': 100.0}]
            })
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 2)
            self.assertEqual(mock_dispatch.call_args_list[0][0][1][0][0], group_jid)
            self.assertEqual(mock_dispatch.call_args_list[1][0][1][0][0], group_jid)

            # 3. Task validated -> group receives it
            mock_dispatch.reset_mock()
            r = self.client.post(f'/api/tasks/{tid}/validate', headers={'Authorization': f'Bearer {admin_tok}'}, json={'approved': True})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            self.assertEqual(mock_dispatch.call_args[0][1][0][0], group_jid)

    def test_coordinator_secure_gmail_and_whatsapp_recovery(self):
        """Coordinator OTP recovery hashes codes, prevents enumeration, locks after 5 attempts, and revokes old sessions."""
        from unittest.mock import patch
        import re

        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        self.assertEqual(
            self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'}).status_code,
            200
        )
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # Worker is forbidden from email settings
        self.assertEqual(self.client.get('/api/settings/email', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 403)

        # Save coordinator recovery email & phone
        r = self.client.put('/api/users/profile', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'email': 'coord@gmail.com',
            'phone': '+212600000001'
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(r.data)['user']['email'], 'coord@gmail.com')

        # Save Gmail SMTP settings (App Password is never returned)
        r = self.client.put('/api/settings/email', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'smtp_enabled': True,
            'smtp_email': 'coord@gmail.com',
            'smtp_password': 'abcd efgh ijkl mnop'
        })
        self.assertEqual(r.status_code, 200)
        ecfg = json.loads(r.data)
        self.assertTrue(ecfg['smtp_enabled'])
        self.assertTrue(ecfg['has_smtp_password'])
        self.assertNotIn('smtp_password', ecfg)

        # Unlock WAHA and enable it
        self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'})
        self.client.put('/api/settings/waha', headers={'Authorization': f'Bearer {admin_tok}'}, json={'waha_enabled': True})

        # Non-existent account returns generic 200 (no account enumeration)
        r_unk = self.client.post('/api/auth/coordinator_forgot', json={'identifier': 'nobody@gmail.com', 'channel': 'both'})
        self.assertEqual(r_unk.status_code, 200)

        # Request OTP via both Gmail and WhatsApp
        captured = {}
        def fake_email(settings, to_email, subj, body):
            m = re.search(r'\b(\d{6})\b', body)
            captured['email_otp'] = m.group(1) if m else None
            return True, 'ok'
        def fake_wa(settings, phone, text):
            m = re.search(r'\b(\d{6})\b', text)
            captured['wa_otp'] = m.group(1) if m else None
            return True, 'ok'

        with patch('app.send_email_tls', side_effect=fake_email), patch('app.send_whatsapp_text', side_effect=fake_wa):
            r = self.client.post('/api/auth/coordinator_forgot', json={'identifier': 'coord@gmail.com', 'channel': 'both'})
            self.assertEqual(r.status_code, 200)

        otp = captured.get('email_otp')
        self.assertIsNotNone(otp)
        self.assertEqual(otp, captured.get('wa_otp'))

        # Verify stored reset_code in DB is HASHED, never plaintext
        from app import get_db
        with app.app_context():
            db = get_db()
            stored_code = db.execute("SELECT reset_code FROM users WHERE username = 'Admin'").fetchone()['reset_code']
        self.assertNotEqual(stored_code, otp)
        self.assertTrue(stored_code.startswith('pbkdf2:') or stored_code.startswith('scrypt:'))

        # Short password (<8 chars) rejected
        r_short = self.client.post('/api/auth/coordinator_reset', json={
            'identifier': 'coord@gmail.com', 'reset_code': otp, 'new_password': 'short'
        })
        self.assertEqual(r_short.status_code, 400)

        # Valid OTP resets password & revokes old admin_tok session
        r_ok = self.client.post('/api/auth/coordinator_reset', json={
            'identifier': 'coord@gmail.com', 'reset_code': otp, 'new_password': 'NewStrongPassword2026!'
        })
        self.assertEqual(r_ok.status_code, 200)

        # Previous session token MUST be revoked now
        self.assertEqual(
            self.client.get('/api/users', headers={'Authorization': f'Bearer {admin_tok}'}).status_code,
            401
        )

        # New password works
        r_login = self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'NewStrongPassword2026!'})
        self.assertEqual(r_login.status_code, 200)

    def test_waha_admin_password_lock_and_custom_screen_permissions(self):
        """WAHA requires Admin password unlock, and Admin can grant/revoke custom screen permissions for any user."""
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # 1. WAHA starts locked
        r_status = self.client.get('/api/settings/waha/lock_status', headers={'Authorization': f'Bearer {admin_tok}'})
        self.assertEqual(r_status.status_code, 200)
        self.assertFalse(json.loads(r_status.data)['unlocked'])

        # Wrong password rejected (403)
        r_bad = self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'wrong'})
        self.assertEqual(r_bad.status_code, 403)

        # Correct Admin password unlocks WAHA
        r_ok = self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'})
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(json.loads(r_ok.data)['unlocked'])

        r_status2 = self.client.get('/api/settings/waha/lock_status', headers={'Authorization': f'Bearer {admin_tok}'})
        self.assertTrue(json.loads(r_status2.data)['unlocked'])

        # Lock again
        self.client.post('/api/settings/waha/lock', headers={'Authorization': f'Bearer {admin_tok}'})
        r_status3 = self.client.get('/api/settings/waha/lock_status', headers={'Authorization': f'Bearer {admin_tok}'})
        self.assertFalse(json.loads(r_status3.data)['unlocked'])

        # 2. Custom screen permissions: worker1 normally cannot access /api/reports (403)
        self.assertEqual(self.client.get('/api/reports', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 403)

        # Admin grants worker1 (id=3) permission to 'tasks' and 'reports'
        r_upd = self.client.put('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'permissions': ['tasks', 'reports']
        })
        self.assertEqual(r_upd.status_code, 200)

        # Active worker1 session is immediately updated and can access /api/reports (200), but NOT /api/audit (403)
        self.assertEqual(self.client.get('/api/reports', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 200)
        self.assertEqual(self.client.get('/api/audit', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 403)

    # --- Phase 2 Security, RBAC, and Workflow Regression Tests ---

    def test_register_blocks_coordinator_and_weak_passwords_and_case_dupes(self):
        # Cannot self-register as coordinator
        r = self.client.post('/api/auth/register', json={
            'username': 'evil_admin', 'password': 'Password123!', 'name': 'Evil', 'role': 'coordinator'
        })
        self.assertEqual(r.status_code, 403)

        # Cannot self-register with arbitrary role
        r_bad_role = self.client.post('/api/auth/register', json={
            'username': 'evil_role', 'password': 'Password123!', 'name': 'Evil', 'role': 'superadmin'
        })
        self.assertEqual(r_bad_role.status_code, 403)

        # Short password rejected
        r_short = self.client.post('/api/auth/register', json={
            'username': 'new_worker', 'password': 'short', 'name': 'Worker', 'role': 'worker'
        })
        self.assertEqual(r_short.status_code, 400)

        # Case-insensitive duplicate username rejected
        r_dup = self.client.post('/api/auth/register', json={
            'username': 'WORKER1', 'password': 'Password123!', 'name': 'Dup Worker', 'role': 'worker'
        })
        self.assertEqual(r_dup.status_code, 400)

    def test_waha_server_side_lock_and_ssrf_validation(self):
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        hdrs = {'Authorization': f'Bearer {admin_tok}'}

        # While locked, mutating/sensitive WAHA endpoints must return 423
        self.assertEqual(self.client.put('/api/settings/waha', headers=hdrs, json={'waha_enabled': True}).status_code, 423)
        self.assertEqual(self.client.post('/api/settings/waha/session/start', headers=hdrs).status_code, 423)
        self.assertEqual(self.client.get('/api/settings/waha/qr', headers=hdrs).status_code, 423)
        self.assertEqual(self.client.get('/api/settings/waha/groups', headers=hdrs).status_code, 423)
        self.assertEqual(self.client.post('/api/settings/waha/test', headers=hdrs, json={'phone': '+212600000001'}).status_code, 423)

        # Unlock
        self.assertEqual(self.client.post('/api/settings/waha/unlock', headers=hdrs, json={'password': 'Admin2026'}).status_code, 200)

        # SSRF / file:// scheme rejected
        r_file = self.client.put('/api/settings/waha', headers=hdrs, json={'waha_url': 'file:///etc/passwd'})
        self.assertEqual(r_file.status_code, 400)

        # Path traversal in waha_session rejected
        r_sess = self.client.put('/api/settings/waha', headers=hdrs, json={'waha_url': 'http://localhost:3000', 'waha_session': '../admin'})
        self.assertEqual(r_sess.status_code, 400)

    def test_logout_and_deactivation_revoke_sessions(self):
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # Logout invalidates token
        self.assertEqual(self.client.post('/api/auth/logout', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 200)
        self.assertEqual(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 401)

        # Login again, then coordinator deactivates worker1 -> token immediately invalidated
        worker_tok2 = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']
        self.assertEqual(self.client.delete('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}).status_code, 200)
        self.assertEqual(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_tok2}'}).status_code, 401)

        # Coordinator cannot deactivate or demote themselves
        self.assertEqual(self.client.delete('/api/users/1', headers={'Authorization': f'Bearer {admin_tok}'}).status_code, 400)
        self.assertEqual(self.client.put('/api/users/1', headers={'Authorization': f'Bearer {admin_tok}'}, json={'role': 'worker'}).status_code, 400)

    def test_task_state_machine_self_approval_and_negative_consumption(self):
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        sup_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'}).data)['token']
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # Create task for worker1
        self.assertEqual(self.client.post('/api/tasks', headers={'Authorization': f'Bearer {sup_tok}'}, json={
            'node_id': 6, 'protocol_id': 1, 'worker_id': 3
        }).status_code, 200)
        task_id = json.loads(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {worker_tok}'}).data)[0]['id']

        # Cannot submit while still 'assigned' (skipping accepted/in_progress)
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
            'notes': 'Skipped steps', 'consumptions': []
        }).status_code, 400)

        # Cannot validate while still 'assigned'
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {sup_tok}'}, json={
            'approved': True
        }).status_code, 400)

        # Cannot jump directly to 'completed' via PUT /api/tasks/<id>
        self.assertEqual(self.client.put(f'/api/tasks/{task_id}', headers={'Authorization': f'Bearer {sup_tok}'}, json={
            'node_id': 6, 'protocol_id': 1, 'worker_id': 3, 'status': 'completed'
        }).status_code, 400)

        # Accept -> Start
        self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'accepted'})
        self.client.post(f'/api/tasks/{task_id}/status', headers={'Authorization': f'Bearer {worker_tok}'}, json={'status': 'in_progress'})

        # Negative consumption rejected
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
            'notes': 'Inflate stock', 'consumptions': [{'item_id': 1, 'quantity': -50}]
        }).status_code, 400)

        # Exceeding stock rejected
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
            'notes': 'Too much', 'consumptions': [{'item_id': 1, 'quantity': 99999}]
        }).status_code, 400)

        # Valid submit -> validate -> completed
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={
            'notes': 'Done properly', 'consumptions': [{'item_id': 1, 'quantity': 1.0}]
        }).status_code, 200)
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {sup_tok}'}, json={
            'approved': True
        }).status_code, 200)

        # Completed task cannot be edited, deleted, re-submitted, or re-validated
        self.assertEqual(self.client.put(f'/api/tasks/{task_id}', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'node_id': 6, 'protocol_id': 1, 'worker_id': 3, 'notes': 'Tamper'
        }).status_code, 400)
        self.assertEqual(self.client.delete(f'/api/tasks/{task_id}', headers={'Authorization': f'Bearer {admin_tok}'}).status_code, 400)
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/submit', headers={'Authorization': f'Bearer {worker_tok}'}, json={'notes': 'Re-submit'}).status_code, 400)
        self.assertEqual(self.client.post(f'/api/tasks/{task_id}/validate', headers={'Authorization': f'Bearer {admin_tok}'}, json={'approved': False, 'rejection_reason': 'Too late'}).status_code, 400)

        # Supervisor self-approval blocked when supervisor is the assigned worker
        self.assertEqual(self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'node_id': 6, 'protocol_id': 1, 'worker_id': 2, 'supervisor_id': 1
        }).status_code, 200)
        sup_tasks = json.loads(self.client.get('/api/tasks', headers={'Authorization': f'Bearer {sup_tok}'}).data)
        sup_tid = next(t['id'] for t in sup_tasks if t['worker_id'] == 2)
        self.client.post(f'/api/tasks/{sup_tid}/status', headers={'Authorization': f'Bearer {sup_tok}'}, json={'status': 'accepted'})
        self.client.post(f'/api/tasks/{sup_tid}/status', headers={'Authorization': f'Bearer {sup_tok}'}, json={'status': 'in_progress'})
        self.client.post(f'/api/tasks/{sup_tid}/submit', headers={'Authorization': f'Bearer {sup_tok}'}, json={'notes': 'Self work'})
        self.assertEqual(self.client.post(f'/api/tasks/{sup_tid}/validate', headers={'Authorization': f'Bearer {sup_tok}'}, json={'approved': True}).status_code, 403)

    def test_custom_permissions_and_sibling_endpoints_and_exports(self):
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        sup_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'supervisor1', 'password': 'password'}).data)['token']
        worker_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'worker1', 'password': 'password'}).data)['token']

        # Revoke 'inventory' and 'reports' from supervisor1 (id=2)
        self.assertEqual(self.client.put('/api/users/2', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'permissions': ['dashboard', 'tasks']
        }).status_code, 200)

        # Sibling endpoints must now return 403 for supervisor1
        self.assertEqual(self.client.get('/api/inventory/logs', headers={'Authorization': f'Bearer {sup_tok}'}).status_code, 403)
        self.assertEqual(self.client.get('/api/inventory/export', headers={'Authorization': f'Bearer {sup_tok}'}).status_code, 403)
        self.assertEqual(self.client.post('/api/inventory/1/adjust', headers={'Authorization': f'Bearer {sup_tok}'}, json={'quantity': 1}).status_code, 403)
        self.assertEqual(self.client.get('/api/reports/export', headers={'Authorization': f'Bearer {sup_tok}'}).status_code, 403)
        self.assertEqual(self.client.put('/api/protocols/1', headers={'Authorization': f'Bearer {sup_tok}'}, json={'name': 'X'}).status_code, 403)

        # Grant worker1 custom 'protocols' screen -> can GET, CANNOT POST/PUT/DELETE
        self.assertEqual(self.client.put('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'permissions': ['dashboard', 'tasks', 'protocols']
        }).status_code, 200)
        self.assertEqual(self.client.get('/api/protocols', headers={'Authorization': f'Bearer {worker_tok}'}).status_code, 200)
        self.assertEqual(self.client.post('/api/protocols', headers={'Authorization': f'Bearer {worker_tok}'}, json={
            'name': 'Unauthorized Proto', 'steps': ['Step 1'], 'estimated_duration': 10
        }).status_code, 403)

    def test_manual_reset_code_lockout_and_audit_commits(self):
        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        # Generate reset code for worker1 (id=3)
        r = self.client.post('/api/users/3/reset_code', headers={'Authorization': f'Bearer {admin_tok}'})
        self.assertEqual(r.status_code, 200)
        real_code = json.loads(r.data)['reset_code']

        # 5 wrong attempts invalidate the code
        for i in range(4):
            bad = self.client.post('/api/auth/recover', json={'username': 'worker1', 'name': 'Waleed Worker', 'reset_code': '000000'})
            self.assertEqual(bad.status_code, 404)
        fifth = self.client.post('/api/auth/recover', json={'username': 'worker1', 'name': 'Waleed Worker', 'reset_code': '000000'})
        self.assertEqual(fifth.status_code, 400)

        # Even the real code no longer works after lockout
        after = self.client.post('/api/auth/recover', json={'username': 'worker1', 'name': 'Waleed Worker', 'reset_code': real_code})
        self.assertEqual(after.status_code, 404)

        # Verify UPDATE_USER audit log is committed
        self.assertEqual(self.client.put('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}, json={'name': 'Waleed Audit Test'}).status_code, 200)
        logs = json.loads(self.client.get('/api/audit', headers={'Authorization': f'Bearer {admin_tok}'}).data)
        self.assertTrue(any(l['action'] == 'UPDATE_USER' for l in logs))

    def test_waha_worker_language_and_image_dispatch(self):
        """Coordinator can override worker WhatsApp language and attach task photos to WhatsApp messages."""
        from unittest.mock import patch

        admin_tok = json.loads(self.client.post('/api/auth/login', json={'username': 'Admin', 'password': 'Admin2026'}).data)['token']
        self.client.post('/api/settings/waha/unlock', headers={'Authorization': f'Bearer {admin_tok}'}, json={'password': 'Admin2026'})

        # Set worker1 phone
        self.client.put('/api/users/3', headers={'Authorization': f'Bearer {admin_tok}'}, json={'phone': '+212600000003'})

        # Configure worker language = 'ar' and waha_send_images = True
        r_cfg = self.client.put('/api/settings/waha', headers={'Authorization': f'Bearer {admin_tok}'}, json={
            'waha_enabled': True,
            'waha_worker_lang': 'ar',
            'waha_send_images': True,
        })
        self.assertEqual(r_cfg.status_code, 200)
        cfg = json.loads(r_cfg.data)
        self.assertEqual(cfg['waha_worker_lang'], 'ar')
        self.assertTrue(cfg['waha_send_images'])

        dummy_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        with patch('app.dispatch_whatsapp_messages') as mock_dispatch:
            r_task = self.client.post('/api/tasks', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'node_id': 6, 'protocol_id': 1, 'worker_id': 3, 'photo_location': dummy_png
            })
            self.assertEqual(r_task.status_code, 200)
            self.assertEqual(mock_dispatch.call_count, 1)
            msg_tuple = mock_dispatch.call_args[0][1][0]
            self.assertEqual(msg_tuple[0], '+212600000003')
            # Arabic protocol title/message used even though worker1's profile language is 'en'
            self.assertIn('مهمة تعقيم جديدة', msg_tuple[1])
            # Saved photo path attached as 3rd element
            self.assertIsNotNone(msg_tuple[2])
            self.assertIn('location_', msg_tuple[2])

        # Test /api/settings/waha/test with attached image calls send_whatsapp_image
        with patch('utils.waha_service.send_whatsapp_image', return_value=(True, 'Sent image')) as mock_img:
            r_test = self.client.post('/api/settings/waha/test', headers={'Authorization': f'Bearer {admin_tok}'}, json={
                'phone': '+212600000003',
                'message': 'Photo test',
                'image': dummy_png,
            })
            self.assertEqual(r_test.status_code, 200)
            mock_img.assert_called_once()

if __name__ == '__main__':
    unittest.main()
