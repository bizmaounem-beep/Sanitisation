"""
report_service.py
-----------------
Shared analytics aggregation and Excel export helpers so /api/reports
and /api/reports/export stay strictly in sync.
"""
import io
import datetime
import openpyxl
from openpyxl.styles import Font, PatternFill, Border, Side
from flask import send_file

EXCEL_MIMETYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

HEADER_FILL = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
NORMAL_FONT = Font(name="Calibri", size=11)
ALERT_FONT = Font(name="Calibri", size=11, bold=True, color="DC2626")
THIN_BORDER = Border(
    left=Side(style='thin', color='E5E7EB'),
    right=Side(style='thin', color='E5E7EB'),
    top=Side(style='thin', color='E5E7EB'),
    bottom=Side(style='thin', color='E5E7EB'),
)


def compute_report_metrics(db, start_date=None, end_date=None):
    """Compute operational, productivity, inventory, and validation metrics."""
    query = (
        "SELECT t.*, p.name as protocol_name, fn.name as node_name, "
        "w.name as worker_name, s.name as supervisor_name "
        "FROM tasks t "
        "JOIN protocols p ON t.protocol_id = p.id "
        "JOIN facility_nodes fn ON t.node_id = fn.id "
        "JOIN users w ON t.worker_id = w.id "
        "JOIN users s ON t.supervisor_id = s.id "
        "WHERE t.status = 'completed'"
    )
    params = []
    if start_date:
        query += " AND date(t.end_time) >= ?"
        params.append(start_date)
    if end_date:
        query += " AND date(t.end_time) <= ?"
        params.append(end_date)

    completed_tasks = db.execute(query, params).fetchall()

    task_durations = []
    worker_times = {}
    machine_times = {}
    supervisor_counts = {}

    for t in completed_tasks:
        supervisor_counts[t['supervisor_name']] = supervisor_counts.get(t['supervisor_name'], 0) + 1
        if t['start_time'] and t['end_time']:
            try:
                start = datetime.datetime.fromisoformat(t['start_time'])
                end = datetime.datetime.fromisoformat(t['end_time'])
                duration_min = (end - start).total_seconds() / 60.0
                if duration_min < 0:
                    continue
                task_durations.append(duration_min)
                worker_times.setdefault(t['worker_name'], []).append(duration_min)
                machine_times.setdefault(t['node_name'], []).append(duration_min)
            except Exception:
                pass

    avg_task_duration = sum(task_durations) / len(task_durations) if task_durations else 0.0

    worker_perf = [
        {'name': name, 'avg_time': round(sum(times) / len(times), 1), 'tasks_completed': len(times)}
        for name, times in worker_times.items()
    ]
    machine_perf = [
        {'name': name, 'avg_time': round(sum(times) / len(times), 1), 'tasks_completed': len(times)}
        for name, times in machine_times.items()
    ]
    supervisor_perf = [
        {'name': name, 'tasks_assigned': count}
        for name, count in supervisor_counts.items()
    ]

    inv_rows = db.execute("SELECT * FROM inventory WHERE is_active = 1").fetchall()
    inventory_data = []
    low_stock_alerts = 0
    for i in inv_rows:
        is_low = i['stock'] <= i['min_stock']
        if is_low:
            low_stock_alerts += 1
        inventory_data.append({
            'id': i['id'],
            'name': i['name'],
            'category': i['category'],
            'stock': i['stock'],
            'min_stock': i['min_stock'],
            'unit': i['unit'],
            'is_low': is_low,
        })

    counts_query = "SELECT status, COUNT(*) as count FROM tasks WHERE 1=1"
    counts_params = []
    if start_date:
        counts_query += " AND date(created_at) >= ?"
        counts_params.append(start_date)
    if end_date:
        counts_query += " AND date(created_at) <= ?"
        counts_params.append(end_date)
    counts_query += " GROUP BY status"
    counts = db.execute(counts_query, counts_params).fetchall()

    status_counts = {c['status']: c['count'] for c in counts}
    for s in ('assigned', 'accepted', 'in_progress', 'pending_validation', 'completed', 'rejected'):
        status_counts.setdefault(s, 0)

    app_query = "SELECT COUNT(*) as count FROM audit_logs WHERE action = 'VALIDATE_TASK_APPROVE'"
    rej_query = "SELECT COUNT(*) as count FROM audit_logs WHERE action = 'VALIDATE_TASK_REJECT'"
    val_params = []
    if start_date:
        app_query += " AND date(created_at) >= ?"
        rej_query += " AND date(created_at) >= ?"
        val_params.append(start_date)
    if end_date:
        app_query += " AND date(created_at) <= ?"
        rej_query += " AND date(created_at) <= ?"
        val_params.append(end_date)

    approvals = db.execute(app_query, val_params).fetchone()['count']
    rejections = db.execute(rej_query, val_params).fetchone()['count']
    total_validations = approvals + rejections
    validation_rate = (approvals / total_validations * 100) if total_validations > 0 else 100.0

    recent_query = (
        "SELECT il.*, i.name as item_name, i.unit "
        "FROM inventory_logs il JOIN inventory i ON il.item_id = i.id "
        "WHERE il.quantity < 0"
    )
    recent_params = []
    if start_date:
        recent_query += " AND date(il.created_at) >= ?"
        recent_params.append(start_date)
    if end_date:
        recent_query += " AND date(il.created_at) <= ?"
        recent_params.append(end_date)
    recent_query += " ORDER BY il.created_at DESC LIMIT 10"
    recent_consumptions = [dict(rc) for rc in db.execute(recent_query, recent_params).fetchall()]

    return {
        'avg_task_duration': round(avg_task_duration, 1),
        'worker_performance': worker_perf,
        'machine_performance': machine_perf,
        'supervisor_performance': supervisor_perf,
        'inventory': inventory_data,
        'low_stock_alerts': low_stock_alerts,
        'status_counts': status_counts,
        'validation_rate': round(validation_rate, 1),
        'recent_consumptions': recent_consumptions,
    }


def style_excel_table(ws, col_count, min_width=12):
    """Apply consistent header fill, borders, and auto-fit column widths to a worksheet."""
    ws.views.sheetView[0].showGridLines = True
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.border = THIN_BORDER
    for row in range(2, ws.max_row + 1):
        for col_idx in range(1, col_count + 1):
            cell = ws.cell(row=row, column=col_idx)
            if cell.font == Font():
                cell.font = NORMAL_FONT
            cell.border = THIN_BORDER
    autofit_columns(ws, min_width=min_width)


def autofit_columns(ws, min_width=12):
    for col in ws.columns:
        max_len = max((len(str(cell.value or '')) for cell in col), default=0)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 4, min_width)


def sanitize_excel_value(val):
    """Prevent Excel/CSV formula injection by prefixing cells starting with =, +, -, @, tab, or CR."""
    if isinstance(val, str) and val and val[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + val
    return val


def sanitize_excel_row(values):
    """Apply formula-injection sanitization to every cell in a row."""
    return [sanitize_excel_value(v) for v in values]


def send_workbook(wb, filename):
    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)
    return send_file(stream, mimetype=EXCEL_MIMETYPE, as_attachment=True, download_name=filename)
