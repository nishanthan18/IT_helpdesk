import os, sqlite3, smtplib, base64
from datetime import datetime, timedelta
from email.message import EmailMessage
from functools import wraps
from urllib.parse import quote
from flask import Flask, render_template, request, redirect, url_for, session, flash, g
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'dev-only-change-this-secret-key')
DB_PATH = os.path.join(os.path.dirname(__file__), 'helpdesk.db')

TEAMS = {
    'Hardware': 'Hardware Support Team',
    'Software': 'Software Support Team',
    'Network': 'Network Support Team',
    'Server': 'Server Support Team',
    'Access / Account': 'Access & Account Support Team',
}
CATEGORIES = list(TEAMS)
PRIORITIES = ['Low', 'Medium', 'High', 'Critical']
STATUSES = ['Open', 'Assigned', 'In Progress', 'Pending User', 'Resolved', 'Closed']
SLA_HOURS = {'Low': 72, 'Medium': 24, 'High': 8, 'Critical': 2}


def now_text(): return datetime.now().strftime('%Y-%m-%d %H:%M:%S')
def parse_dt(value):
    try: return datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError): return datetime.now()

def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys=ON')
    return g.db

@app.teardown_appcontext
def close_db(_err=None):
    conn = g.pop('db', None)
    if conn: conn.close()

def init_db():
    with sqlite3.connect(DB_PATH) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','user','support')),
          team_category TEXT, phone TEXT, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tickets(
          id INTEGER PRIMARY KEY AUTOINCREMENT, requester_id INTEGER NOT NULL, requester_email TEXT NOT NULL,
          title TEXT NOT NULL, category TEXT NOT NULL, priority TEXT NOT NULL, description TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'Open', assigned_team TEXT, assigned_person TEXT, assigned_email TEXT,
          assigned_phone TEXT, assigned_support_id INTEGER, assignment_method TEXT DEFAULT 'Pending',
          sla_due TEXT, resolution_note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          FOREIGN KEY(requester_id) REFERENCES users(id));
        CREATE TABLE IF NOT EXISTS ticket_history(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, changed_by TEXT NOT NULL,
          action TEXT NOT NULL, created_at TEXT NOT NULL,
          FOREIGN KEY(ticket_id) REFERENCES tickets(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS notifications(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, recipient TEXT NOT NULL,
          channel TEXT NOT NULL, event TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL);
        ''')
        # Safe schema upgrades for an earlier IT Desk Pro database.
        cols = {r[1] for r in c.execute('PRAGMA table_info(tickets)')}
        upgrades = {'assignment_method': "TEXT DEFAULT 'Pending'", 'sla_due': 'TEXT', 'resolution_note': 'TEXT'}
        for name, typ in upgrades.items():
            if name not in cols: c.execute(f'ALTER TABLE tickets ADD COLUMN {name} {typ}')
        ucols = {r[1] for r in c.execute('PRAGMA table_info(users)')}
        if 'active' not in ucols: c.execute('ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
        if not c.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone():
            c.execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',
                      ('IT Desk Admin','admin@itdesk.local',generate_password_hash('Admin@123'),'admin',now_text()))
        if not c.execute("SELECT id FROM users WHERE email='employee@company.local'").fetchone():
            c.execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',
                      ('Demo Employee','employee@company.local',generate_password_hash('User@123'),'user',now_text()))

def log_event(ticket_id, actor, action):
    db().execute('INSERT INTO ticket_history(ticket_id,changed_by,action,created_at) VALUES(?,?,?,?)',
                 (ticket_id, actor, action, now_text()))

def send_email(to_addr, subject, body, ticket_id=None, event='Update'):
    host = os.getenv('MAIL_SERVER')
    if not host:
        result = 'Not configured'
    else:
        msg = EmailMessage(); msg['Subject'] = subject
        msg['From'] = os.getenv('MAIL_FROM', os.getenv('MAIL_USERNAME', 'itdesk@localhost'))
        msg['To'] = to_addr; msg.set_content(body)
        try:
            with smtplib.SMTP(host, int(os.getenv('MAIL_PORT', '587')), timeout=15) as server:
                if os.getenv('MAIL_USE_TLS', 'true').lower() == 'true': server.starttls()
                if os.getenv('MAIL_USERNAME'): server.login(os.getenv('MAIL_USERNAME'), os.getenv('MAIL_PASSWORD',''))
                server.send_message(msg)
            result = 'Sent'
        except Exception as exc: result = 'Failed: ' + str(exc)[:180]
    db().execute('INSERT INTO notifications(ticket_id,recipient,channel,event,result,created_at) VALUES(?,?,?,?,?,?)',
                 (ticket_id, to_addr, 'Email', event, result, now_text()))
    db().commit()
    return result

def try_voice_call(phone, ticket):
    sid, token, from_phone = os.getenv('TWILIO_ACCOUNT_SID'), os.getenv('TWILIO_AUTH_TOKEN'), os.getenv('TWILIO_PHONE_NUMBER')
    if not (sid and token and from_phone and phone):
        result = 'Not configured'
        db().execute('INSERT INTO notifications(ticket_id,recipient,channel,event,result,created_at) VALUES(?,?,?,?,?,?)',
                     (ticket['id'], phone or 'No phone number', 'Phone', 'New ticket call', result, now_text()))
        db().commit()
        return result
    try:
        import requests
        message = f"New {ticket['priority']} priority {ticket['category']} support ticket number {ticket['id']}. Please sign in to IT Desk Pro to review the issue."
        twiml = f'<Response><Say>{message}</Say></Response>'
        url = f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json'
        response = requests.post(url, data={'To': phone, 'From': from_phone, 'Twiml': twiml}, auth=(sid, token), timeout=20)
        response.raise_for_status(); result = 'Call initiated'
    except Exception as exc: result = 'Failed: ' + str(exc)[:180]
    db().execute('INSERT INTO notifications(ticket_id,recipient,channel,event,result,created_at) VALUES(?,?,?,?,?,?)',
                 (ticket['id'], phone, 'Phone', 'New ticket call', result, now_text()))
    db().commit(); return result

def notify_assignment(ticket_id):
    t = db().execute('SELECT * FROM tickets WHERE id=?', (ticket_id,)).fetchone()
    if not t or not t['assigned_email']: return
    body = (f"Ticket #{t['id']}: {t['title']}\nCategory: {t['category']}\nPriority: {t['priority']}\n"
            f"Requester: {t['requester_email']}\nDescription: {t['description']}\n\nPlease sign in to IT Desk Pro to manage this ticket.")
    send_email(t['assigned_email'], f"IT Desk Pro: Ticket #{t['id']} assigned to you", body, ticket_id, 'Ticket assigned to support')
    user_body = (f"Your support ticket #{t['id']} has been automatically assigned.\nTeam: {t['assigned_team']}\n"
                 f"Support person: {t['assigned_person']}\nEmail: {t['assigned_email']}\nPhone: {t['assigned_phone']}\nStatus: {t['status']}")
    send_email(t['requester_email'], f"IT Desk Pro: Support team assigned for ticket #{t['id']}", user_body, ticket_id, 'Assignment update to requester')
    try_voice_call(t['assigned_phone'], t)

def auto_assign(ticket_id, category):
    # Route to the matching category; choose the active member with the fewest active tickets.
    member = db().execute('''SELECT u.*, COUNT(t.id) AS workload FROM users u
        LEFT JOIN tickets t ON t.assigned_support_id=u.id AND t.status NOT IN ('Resolved','Closed')
        WHERE u.role='support' AND u.active=1 AND u.team_category=?
        GROUP BY u.id ORDER BY workload ASC, u.id ASC LIMIT 1''', (category,)).fetchone()
    if not member:
        log_event(ticket_id, 'Automation Engine', f'Routing rule matched {TEAMS[category]}, but no active team member is available. Ticket queued for admin attention.')
        db().execute("UPDATE tickets SET status='Open',assignment_method='Auto-route queued',updated_at=? WHERE id=?", (now_text(),ticket_id))
        db().commit(); return False
    team = TEAMS[category]; now = now_text()
    db().execute('''UPDATE tickets SET assigned_team=?,assigned_person=?,assigned_email=?,assigned_phone=?,
        assigned_support_id=?,status='Assigned',assignment_method='Automatic category routing',updated_at=? WHERE id=?''',
        (team,member['name'],member['email'],member['phone'],member['id'],now,ticket_id))
    log_event(ticket_id, 'Automation Engine', f'Automatically routed to {team} and assigned to {member["name"]} using lowest active workload.')
    db().commit(); notify_assignment(ticket_id); return True

def process_queued_tickets(category):
    queued = db().execute("SELECT id FROM tickets WHERE category=? AND assigned_support_id IS NULL AND status='Open' ORDER BY id ASC", (category,)).fetchall()
    for item in queued:
        auto_assign(item['id'], category)

def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            if not session.get('user_id'):
                flash('Please log in first.', 'warning'); return redirect(url_for('login'))
            if role and session.get('role') != role:
                flash('You do not have permission to access this page.', 'danger'); return redirect(url_for('dashboard'))
            return fn(*a, **kw)
        return wrapped
    return deco

@app.context_processor
def globals_for_templates(): return {'categories': CATEGORIES, 'priorities': PRIORITIES, 'statuses': STATUSES, 'teams': TEAMS}

@app.route('/')
def home(): return redirect(url_for('dashboard') if session.get('user_id') else url_for('login'))

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method == 'POST':
        email=request.form.get('email','').strip().lower(); password=request.form.get('password','')
        row=db().execute('SELECT * FROM users WHERE email=? AND active=1',(email,)).fetchone()
        if row and check_password_hash(row['password_hash'],password):
            session.clear(); session.update(user_id=row['id'],name=row['name'],email=row['email'],role=row['role'],team_category=row['team_category'])
            return redirect(url_for('dashboard'))
        flash('Invalid credentials or inactive account.','danger')
    return render_template('login.html')

@app.route('/register', methods=['GET','POST'])
def register():
    if request.method=='POST':
        name=request.form.get('name','').strip(); email=request.form.get('email','').strip().lower(); password=request.form.get('password','')
        if not name or '@' not in email or len(password)<8: flash('Enter valid details. Password must be at least 8 characters.','danger')
        else:
            try:
                db().execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',(name,email,generate_password_hash(password),'user',now_text())); db().commit()
                flash('Account created. Please sign in.','success'); return redirect(url_for('login'))
            except sqlite3.IntegrityError: flash('This email already has an account.','danger')
    return render_template('register.html')

@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))

@app.route('/dashboard')
@login_required()
def dashboard():
    if session['role']=='admin':
        tickets=db().execute('SELECT * FROM tickets ORDER BY id DESC').fetchall()
        stats={'total':len(tickets),'open':sum(t['status']=='Open' for t in tickets),'assigned':sum(t['status']=='Assigned' for t in tickets),
               'progress':sum(t['status']=='In Progress' for t in tickets),'resolved':sum(t['status'] in ('Resolved','Closed') for t in tickets),
               'critical':sum(t['priority']=='Critical' for t in tickets),'queued':sum(not t['assigned_support_id'] for t in tickets)}
        members=db().execute("SELECT u.*, (SELECT COUNT(*) FROM tickets t WHERE t.assigned_support_id=u.id AND t.status NOT IN ('Resolved','Closed')) AS workload FROM users u WHERE role='support' ORDER BY team_category,name").fetchall()
        notifications=db().execute('SELECT * FROM notifications ORDER BY id DESC LIMIT 20').fetchall()
        recent=db().execute('SELECT * FROM ticket_history ORDER BY id DESC LIMIT 18').fetchall()
        return render_template('admin_dashboard.html',tickets=tickets,stats=stats,support_members=members,notifications=notifications,recent=recent)
    if session['role']=='support':
        tickets=db().execute('SELECT * FROM tickets WHERE assigned_support_id=? ORDER BY id DESC',(session['user_id'],)).fetchall()
        return render_template('support_dashboard.html',tickets=tickets)
    tickets=db().execute('SELECT * FROM tickets WHERE requester_id=? ORDER BY id DESC',(session['user_id'],)).fetchall()
    return render_template('user_dashboard.html',tickets=tickets)

@app.route('/tickets/new',methods=['GET','POST'])
@login_required('user')
def new_ticket():
    if request.method=='POST':
        title=request.form.get('title','').strip(); category=request.form.get('category',''); priority=request.form.get('priority',''); desc=request.form.get('description','').strip()
        if not title or category not in CATEGORIES or priority not in PRIORITIES or not desc: flash('Complete all ticket fields.','danger')
        else:
            created=datetime.now(); due=created+timedelta(hours=SLA_HOURS[priority]); stamp=created.strftime('%Y-%m-%d %H:%M:%S')
            cur=db().execute('''INSERT INTO tickets(requester_id,requester_email,title,category,priority,description,status,sla_due,created_at,updated_at)
                VALUES(?,?,?,?,?,?,'Open',?,?,?)''',(session['user_id'],session['email'],title,category,priority,desc,due.strftime('%Y-%m-%d %H:%M:%S'),stamp,stamp))
            tid=cur.lastrowid; log_event(tid,session['email'],'Ticket submitted by end user.')
            db().execute('INSERT INTO notifications(ticket_id,recipient,channel,event,result,created_at) VALUES(?,?,?,?,?,?)',(tid,'Admin Portal','In-app','New ticket created','Visible in admin dashboard',stamp)); db().commit()
            auto_assign(tid,category)
            flash(f'Ticket #{tid} created. Category-based automatic routing has been processed.','success')
            return redirect(url_for('ticket_detail',ticket_id=tid))
    return render_template('new_ticket.html')

@app.route('/tickets/<int:ticket_id>')
@login_required()
def ticket_detail(ticket_id):
    t=db().execute('SELECT * FROM tickets WHERE id=?',(ticket_id,)).fetchone()
    if not t: flash('Ticket not found.','danger'); return redirect(url_for('dashboard'))
    role=session['role']
    if role=='user' and t['requester_id']!=session['user_id']: flash('Access denied.','danger'); return redirect(url_for('dashboard'))
    if role=='support' and t['assigned_support_id']!=session['user_id']: flash('This ticket is not assigned to you.','danger'); return redirect(url_for('dashboard'))
    history=db().execute('SELECT * FROM ticket_history WHERE ticket_id=? ORDER BY id DESC',(ticket_id,)).fetchall()
    members=db().execute("SELECT * FROM users WHERE role='support' AND active=1 AND team_category=? ORDER BY name",(t['category'],)).fetchall() if role=='admin' else []
    notices=db().execute('SELECT * FROM notifications WHERE ticket_id=? ORDER BY id DESC',(ticket_id,)).fetchall() if role=='admin' else []
    return render_template('ticket_detail.html',ticket=t,history=history,support_members=members,notifications=notices)

@app.route('/admin/tickets/<int:ticket_id>/reassign',methods=['POST'])
@login_required('admin')
def reassign_ticket(ticket_id):
    t=db().execute('SELECT * FROM tickets WHERE id=?',(ticket_id,)).fetchone(); member_id=request.form.get('support_id','')
    member=db().execute("SELECT * FROM users WHERE id=? AND role='support' AND active=1",(member_id,)).fetchone()
    if not t or not member or member['team_category']!=t['category']:
        flash('Choose an active member from the ticket category team.','danger'); return redirect(url_for('ticket_detail',ticket_id=ticket_id))
    db().execute('UPDATE tickets SET assigned_team=?,assigned_person=?,assigned_email=?,assigned_phone=?,assigned_support_id=?,status=CASE WHEN status=\'Open\' THEN \'Assigned\' ELSE status END,assignment_method=\'Admin override\',updated_at=? WHERE id=?',
                 (TEAMS[t['category']],member['name'],member['email'],member['phone'],member['id'],now_text(),ticket_id))
    log_event(ticket_id,session['email'],f'Admin manually assigned/reassigned ticket to {member["name"]} ({member["email"]}).'); db().commit(); notify_assignment(ticket_id)
    flash('Ticket reassigned and notifications processed.','success'); return redirect(url_for('ticket_detail',ticket_id=ticket_id))

@app.route('/admin/team-members',methods=['POST'])
@login_required('admin')
def create_team_member():
    name=request.form.get('name','').strip(); email=request.form.get('email','').strip().lower(); password=request.form.get('password',''); category=request.form.get('team_category',''); phone=request.form.get('phone','').strip()
    if not name or '@' not in email or len(password)<8 or category not in CATEGORIES or not phone: flash('Complete all fields. Password must be at least 8 characters.','danger')
    else:
        try:
            db().execute('INSERT INTO users(name,email,password_hash,role,team_category,phone,created_at) VALUES(?,?,?,?,?,?,?)',(name,email,generate_password_hash(password),'support',category,phone,now_text())); db().commit(); process_queued_tickets(category); flash('Support account created. Any queued tickets in this category were automatically routed where possible.','success')
        except sqlite3.IntegrityError: flash('This email already exists.','danger')
    return redirect(url_for('dashboard')+'#team-members')

@app.route('/admin/team-members/<int:user_id>/toggle',methods=['POST'])
@login_required('admin')
def toggle_member(user_id):
    member=db().execute("SELECT * FROM users WHERE id=? AND role='support'",(user_id,)).fetchone()
    if member:
        active=0 if member['active'] else 1; db().execute('UPDATE users SET active=? WHERE id=?',(active,user_id)); db().commit();
        if active: process_queued_tickets(member['team_category'])
        flash('Support account '+('activated; queued tickets were checked for routing.' if active else 'deactivated.'),'success')
    return redirect(url_for('dashboard')+'#team-members')

@app.route('/tickets/<int:ticket_id>/status',methods=['POST'])
@login_required()
def update_status(ticket_id):
    t=db().execute('SELECT * FROM tickets WHERE id=?',(ticket_id,)).fetchone(); status=request.form.get('status',''); note=request.form.get('resolution_note','').strip()
    if not t or session['role'] not in ('admin','support') or (session['role']=='support' and t['assigned_support_id']!=session['user_id']):
        flash('You cannot update this ticket.','danger'); return redirect(url_for('dashboard'))
    if status not in STATUSES: flash('Invalid status.','danger')
    else:
        db().execute('UPDATE tickets SET status=?,resolution_note=CASE WHEN ?=\'Resolved\' THEN ? ELSE resolution_note END,updated_at=? WHERE id=?',(status,status,note,now_text(),ticket_id))
        log_event(ticket_id,session['email'],f'Status updated to {status}.'+(f' Resolution: {note}' if status=='Resolved' and note else ''))
        db().commit()
        if status in ('Resolved','Closed'):
            send_email(t['requester_email'],f'IT Desk Pro: Ticket #{ticket_id} {status}',f'Your ticket #{ticket_id} is now {status}.\nResolution: {note or "Please contact the support team if you need more information."}',ticket_id,'Resolution update to requester')
        flash('Ticket status updated and activity recorded.','success')
    return redirect(url_for('ticket_detail',ticket_id=ticket_id))

if __name__=='__main__':
    init_db()
    app.run(host='127.0.0.1',port=5000,debug=True)
