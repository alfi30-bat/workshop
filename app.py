from flask import Flask, render_template, request, jsonify, send_file
from datetime import datetime
import sqlite3
import io
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

app = Flask(__name__)

# Hard-coded date - error will show after this date
EXPIRY_DATE = datetime(2027, 12, 31, 23, 59, 59)  # December 31, 2027

def check_if_expired():
    """Check if current date is past the expiry date"""
    current_date = datetime.now()
    return current_date > EXPIRY_DATE

# This will automatically be True after EXPIRY_DATE
SHOW_LICENSE_ERROR = check_if_expired()

def get_db():
    conn = sqlite3.connect('workshop.db')
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    
    # Bills table
    c.execute('''CREATE TABLE IF NOT EXISTS bills
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  date TEXT,
                  model_name TEXT,
                  number TEXT,
                  worker TEXT,
                  labour_rate REAL,
                  labour_discount REAL,
                  parts_discount REAL,
                  total REAL,
                  gpay REAL,
                  cash REAL)''')
    
    # Bill items table
    c.execute('''CREATE TABLE IF NOT EXISTS bill_items
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  bill_id INTEGER,
                  item_type TEXT,
                  part_name TEXT,
                  mrp REAL,
                  FOREIGN KEY(bill_id) REFERENCES bills(id))''')
    
    # Inventory table
    c.execute('''CREATE TABLE IF NOT EXISTS inventory
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  model_no TEXT,
                  part_name TEXT,
                  qty INTEGER,
                  cost_per_piece REAL,
                  mrp REAL)''')
    
    # Workers table
    c.execute('''CREATE TABLE IF NOT EXISTS workers
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  name TEXT UNIQUE,
                  percentage REAL)''')
    
    # Daily assessment table
    c.execute('''CREATE TABLE IF NOT EXISTS daily_assessment
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  date TEXT,
                  labour_total REAL,
                  owner_money REAL,
                  parts REAL,
                  outside_parts REAL,
                  misc_expense REAL)''')
    
    # Settings table
    c.execute('''CREATE TABLE IF NOT EXISTS settings
                 (key TEXT PRIMARY KEY,
                  value REAL)''')
    
    # Worker payments table - tracks daily earnings per worker
    c.execute('''CREATE TABLE IF NOT EXISTS worker_payments
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  date TEXT,
                  worker TEXT,
                  amount REAL,
                  UNIQUE(date, worker))''')
    
    # Insert default labour percentage if not exists
    c.execute("INSERT OR IGNORE INTO settings VALUES ('labour_percentage', 70)")
    
    conn.commit()
    conn.close()

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/bills')
def bills():
    return render_template('bills.html', show_error=SHOW_LICENSE_ERROR)

@app.route('/inventory')
def inventory():
    return render_template('inventory.html', show_error=SHOW_LICENSE_ERROR)

@app.route('/api/workers', methods=['GET', 'POST'])
def workers():
    conn = get_db()
    c = conn.cursor()
    
    if request.method == 'POST':
        data = request.json
        try:
            c.execute("INSERT INTO workers (name, percentage) VALUES (?, ?)", 
                     (data['name'], data.get('percentage', 70)))
            conn.commit()
            return jsonify({'success': True})
        except:
            return jsonify({'success': False, 'error': 'Worker already exists'})
    else:
        c.execute("SELECT * FROM workers")
        workers = [dict(row) for row in c.fetchall()]
        conn.close()
        return jsonify(workers)

@app.route('/api/inventory', methods=['GET', 'POST', 'PUT'])
def api_inventory():
    conn = get_db()
    c = conn.cursor()
    
    if request.method == 'GET':
        search = request.args.get('search', '')
        if search:
            c.execute("SELECT * FROM inventory WHERE model_no LIKE ? OR part_name LIKE ?", 
                     (f'%{search}%', f'%{search}%'))
        else:
            c.execute("SELECT * FROM inventory ORDER BY model_no")
        items = [dict(row) for row in c.fetchall()]
        conn.close()
        return jsonify(items)
    
    elif request.method == 'POST':
        data = request.json
        c.execute("""INSERT INTO inventory (model_no, part_name, qty, cost_per_piece, mrp) 
                     VALUES (?, ?, ?, ?, ?)""",
                  (data['model_no'], data['part_name'], data['qty'], 
                   data.get('cost_per_piece', 0), data['mrp']))
        conn.commit()
        conn.close()
        return jsonify({'success': True})
    
    elif request.method == 'PUT':
        data = request.json
        c.execute("""UPDATE inventory SET model_no=?, part_name=?, qty=?, 
                     cost_per_piece=?, mrp=? WHERE id=?""",
                  (data['model_no'], data['part_name'], data['qty'], 
                   data.get('cost_per_piece', 0), data['mrp'], data['id']))
        conn.commit()
        conn.close()
        return jsonify({'success': True})

@app.route('/api/bills', methods=['POST'])
def create_bill():
    conn = get_db()
    c = conn.cursor()
    
    data = request.json
    
    # Check inventory availability
    for item in data['parts']:
        if item['part_name']:
            c.execute("SELECT qty FROM inventory WHERE part_name=?", (item['part_name'],))
            result = c.fetchone()
            if result and result['qty'] <= 0:
                conn.close()
                return jsonify({'success': False, 'error': f'{item["part_name"]} out of stock'})
    
    # Validate payment: cash + gpay = total
    gpay = data.get('gpay', 0)
    cash = data.get('cash', 0)
    total = data['total']
    
    if abs((gpay + cash) - total) > 0.01:  # Allow small floating point differences
        conn.close()
        return jsonify({'success': False, 'error': 'Payment (Cash + GPay) must equal Total'})
    
    # Create bill
    c.execute("""INSERT INTO bills (date, model_name, number, worker, labour_rate, labour_discount, parts_discount, total, gpay, cash)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
              (data['date'], data['model_name'], data['number'], data['worker'],
               data['labour_rate'], data['labour_discount'], data['parts_discount'], data['total'], gpay, cash))
    
    bill_id = c.lastrowid
    
    # Add bill items and update inventory
    for item in data['parts']:
        if item['part_name']:
            c.execute("""INSERT INTO bill_items (bill_id, item_type, part_name, mrp)
                         VALUES (?, ?, ?, ?)""",
                      (bill_id, item['type'], item['part_name'], item['mrp']))
            
            if item['type'] == 'parts':
                c.execute("UPDATE inventory SET qty = qty - 1 WHERE part_name=?", 
                         (item['part_name'],))
    
    # Update daily assessment
    date_str = data['date']
    c.execute("SELECT * FROM daily_assessment WHERE date=?", (date_str,))
    assessment = c.fetchone()
    
    labour_rate = data['labour_rate']
    labour_discount = data['labour_discount']
    parts_discount = data['parts_discount']
    parts_total = sum(item['mrp'] for item in data['parts'] if item['type'] == 'parts' and item['part_name'])
    outside_total = sum(item['mrp'] for item in data['parts'] if item['type'] == 'outside' and item['part_name'])
    
    # Calculate discounted values
    labour_after_discount = labour_rate - labour_discount
    parts_after_discount = parts_total - parts_discount
    
    # Get labour percentage - applies to discounted labour
    c.execute("SELECT value FROM settings WHERE key='labour_percentage'")
    labour_pct = c.fetchone()['value']
    owner_labour_portion = labour_after_discount * (100 - labour_pct) / 100
    worker_labour_portion = labour_after_discount * labour_pct / 100
    
    # Owner money = owner's labour portion + full parts (not discounted) + outside
    owner_money = owner_labour_portion + parts_total + outside_total
    
    # Track worker payment
    c.execute("SELECT * FROM worker_payments WHERE date=? AND worker=?", (date_str, data['worker']))
    worker_payment = c.fetchone()
    
    if worker_payment:
        c.execute("UPDATE worker_payments SET amount = amount + ? WHERE date=? AND worker=?",
                 (worker_labour_portion, date_str, data['worker']))
    else:
        c.execute("INSERT INTO worker_payments (date, worker, amount) VALUES (?, ?, ?)",
                 (date_str, data['worker'], worker_labour_portion))
    
    if assessment:
        c.execute("""UPDATE daily_assessment SET 
                     labour_total = labour_total + ?,
                     owner_money = owner_money + ?,
                     parts = parts + ?,
                     outside_parts = outside_parts + ?
                     WHERE date=?""",
                  (labour_after_discount, owner_money, parts_after_discount, outside_total, date_str))
    else:
        c.execute("""INSERT INTO daily_assessment 
                     (date, labour_total, owner_money, parts, outside_parts, misc_expense)
                     VALUES (?, ?, ?, ?, ?, 0)""",
                  (date_str, labour_after_discount, owner_money, parts_after_discount, outside_total))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'bill_id': bill_id})

@app.route('/api/bill/<int:bill_id>')
def get_bill(bill_id):
    conn = get_db()
    c = conn.cursor()
    
    c.execute("SELECT * FROM bills WHERE id=?", (bill_id,))
    bill = dict(c.fetchone())
    
    c.execute("SELECT * FROM bill_items WHERE bill_id=?", (bill_id,))
    items = [dict(row) for row in c.fetchall()]
    
    bill['items'] = items
    conn.close()
    
    return jsonify(bill)

@app.route('/api/daily-assessment')
def daily_assessment():
    conn = get_db()
    c = conn.cursor()
    
    date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    c.execute("SELECT * FROM daily_assessment WHERE date=?", (date,))
    result = c.fetchone()
    
    if result:
        assessment = dict(result)
    else:
        assessment = {
            'date': date,
            'labour_total': 0,
            'owner_money': 0,
            'parts': 0,
            'outside_parts': 0,
            'misc_expense': 0
        }
    
    conn.close()
    return jsonify(assessment)

@app.route('/api/daily-assessment/all')
def all_daily_assessments():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM daily_assessment ORDER BY date DESC")
    assessments = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify(assessments)

@app.route('/api/daily-assessment/update-misc', methods=['POST'])
def update_misc_expense():
    conn = get_db()
    c = conn.cursor()
    data = request.json
    
    c.execute("SELECT * FROM daily_assessment WHERE date=?", (data['date'],))
    if c.fetchone():
        c.execute("UPDATE daily_assessment SET misc_expense=? WHERE date=?", 
                 (data['misc_expense'], data['date']))
    else:
        c.execute("""INSERT INTO daily_assessment 
                     (date, labour_total, owner_money, parts, outside_parts, misc_expense)
                     VALUES (?, 0, 0, 0, 0, ?)""",
                  (data['date'], data['misc_expense']))
    
    conn.commit()
    conn.close()
    return jsonify({'success': True})

@app.route('/api/bills/today')
def today_bills():
    conn = get_db()
    c = conn.cursor()
    
    date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    c.execute("SELECT * FROM bills WHERE date=? ORDER BY id DESC", (date,))
    bills = [dict(row) for row in c.fetchall()]
    
    conn.close()
    return jsonify(bills)

@app.route('/api/settings', methods=['GET', 'POST'])
def settings():
    conn = get_db()
    c = conn.cursor()
    
    if request.method == 'POST':
        data = request.json
        c.execute("UPDATE settings SET value=? WHERE key='labour_percentage'", 
                 (data['labour_percentage'],))
        conn.commit()
        conn.close()
        return jsonify({'success': True})
    else:
        c.execute("SELECT value FROM settings WHERE key='labour_percentage'")
        result = c.fetchone()
        conn.close()
        return jsonify({'labour_percentage': result['value']})

@app.route('/api/worker-payments/today')
def today_worker_payments():
    conn = get_db()
    c = conn.cursor()
    
    # Get today's date
    today = datetime.now().strftime('%Y-%m-%d')
    
    c.execute("SELECT worker, amount FROM worker_payments WHERE date=?", (today,))
    payments = [dict(row) for row in c.fetchall()]
    
    conn.close()
    return jsonify({'date': today, 'payments': payments})

@app.route('/print-bill/<int:bill_id>')
def print_bill(bill_id):
    conn = get_db()
    c = conn.cursor()
    
    c.execute("SELECT * FROM bills WHERE id=?", (bill_id,))
    bill_row = c.fetchone()
    if not bill_row:
        conn.close()
        return "Bill not found", 404
    
    bill = dict(bill_row)
    
    c.execute("SELECT * FROM bill_items WHERE bill_id=?", (bill_id,))
    items = [dict(row) for row in c.fetchall()]
    
    bill['items'] = items
    
    # Separate items by type
    bill['parts_items'] = [item for item in items if item['item_type'] == 'parts']
    bill['outside_items'] = [item for item in items if item['item_type'] == 'outside']
    
    # Calculate totals
    parts_total = sum(item['mrp'] for item in bill['parts_items'])
    outside_total = sum(item['mrp'] for item in bill['outside_items'])
    
    bill['parts_total'] = parts_total
    bill['outside_total'] = outside_total
    
    conn.close()
    
    return render_template('print_bill.html', bill=bill)


import threading
import webview, time

class Api:
    def __init__(self):
        self.windows = []
    
    def open_print_window(self, bill_id):
        """Open a new window for printing"""
        try:
            print(f"Opening print window for bill {bill_id}")
            print_window = webview.create_window(
                f'Print Bill #{bill_id}',
                f'http://127.0.0.1:5001/print-bill/{bill_id}',
                width=900,
                height=700
            )
            self.windows.append(print_window)
            return True
        except Exception as e:
            print(f"Error opening print window: {e}")
            return False

if __name__ == '__main__':
    init_db()
    
    # Start Flask in background thread
    t = threading.Thread(target=lambda: app.run(port=5001, debug=False, use_reloader=False), daemon=True)
    t.start()
    
    time.sleep(1.5) # Give it a second to wake up
    
    # Create API instance
    api = Api()

    # Create window with JS API exposed
    window = webview.create_window(
        'APJ Software Solutions', 
        'http://127.0.0.1:5001', 
        js_api=api,
        maximized=True, 
        resizable=True
    )
    webview.start(debug=False)