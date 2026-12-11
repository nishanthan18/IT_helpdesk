# IT Desk Pro — Automated IT Incident & Ticket Management

A Flask + SQLite application with three role-based portals: Admin, End User, and Support Team. New tickets are automatically routed by category and assigned to the active matching-category support member with the lowest number of active tickets. Admin has complete visibility of tickets, routing, assignment, lifecycle history, SLA targets, and notification delivery results.

## Main features

- Separate login for Admin, End Users, and Support Team members.
- End users register, submit tickets, and track their own requests.
- Categories: Hardware, Software, Network, Server, Access / Account.
- Priorities: Low, Medium, High, Critical.
- Automatic category routing: the selected category determines the destination team.
- Automatic individual assignment: chooses the active matching-team member with the lowest active workload.
- If no matching active support member exists, ticket stays Open and is clearly flagged in the Admin Console for action.
- Support members see only tickets assigned to their account and can update progress.
- End users see assigned team, assigned person's name, email, and phone; email and phone are clickable.
- Admin can override/reassign an automated assignment, activate/deactivate support accounts, and see each member's active workload.
- Admin dashboard shows all tickets, counts, unassigned queue, assignment method, assigned contact, status, recent activity, and notification delivery log.
- Ticket audit trail records creation, automated routing, admin reassignment, and status changes.
- Priority-based target resolution times (Low 72h, Medium 24h, High 8h, Critical 2h).
- Email notifications on assignment and resolution when SMTP is configured.
- Optional automated voice-call alert to assigned support staff using Twilio when credentials are configured.
- SQLite database is created automatically. Existing earlier databases are upgraded with new fields.

## Run on Windows PowerShell

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

Open http://127.0.0.1:5000

The application loads `.env` automatically using `python-dotenv`. Add your real SMTP and/or Twilio credentials there. Do not commit real credentials.

## Demo login

- Admin: `admin@itdesk.local` / `Admin@123`
- End User: `employee@company.local` / `User@123`
- Support: create individual accounts in Admin Console → Support Team & Routing Directory.

## Automatic routing process

1. Employee submits a ticket and selects a category.
2. The routing engine maps the category to its support team.
3. The engine finds active support accounts registered for that category.
4. It calculates each member's active ticket workload and assigns the ticket to the least-loaded member.
5. The ticket is visible immediately in the Admin Console and the assigned support member's workspace.
6. The employee sees the assigned team's and person's email/phone details.
7. Assignment email is attempted if SMTP is configured. A Twilio voice call is attempted if Twilio credentials are configured.
8. Support staff update status and add resolution notes. Admin sees every change in the activity timeline.
9. On Resolved/Closed, the system attempts an email update to the requester when SMTP is configured.

## Notification setup

Configure the variables in `.env.example` as real environment variables. Gmail requires an App Password if using Gmail SMTP with two-step verification. Twilio requires an active account, a purchased/verified caller ID, and a valid destination number. Voice calls are optional; without Twilio configuration, the support phone number remains visible and clickable in the user portal. Notification attempts and their results are recorded in the Admin Console.

## Important deployment notes

- Change `SECRET_KEY` to a long random value.
- Change the demo admin password before deployment (the demo account is created only on an empty database).
- Use HTTPS and a production WSGI server; do not run Flask debug mode in production.
- Add CSRF protection, rate limiting, password reset, audit retention policies, and proper organization email/domain verification before exposing this app to the public internet.
- The SLA values are target timestamps for visibility; background escalation timers and integrations with monitoring platforms are not included in this local prototype.
