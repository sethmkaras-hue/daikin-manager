import os
import smtplib
import ssl
from email.message import EmailMessage


def enabled():
    return os.getenv("SMTP_ENABLED", "false").lower() == "true"


def deliver(subject, body):
    username, password = os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD")
    to = [address.strip() for address in os.getenv("EMAIL_TO", "").split(",") if address.strip()]
    if not username or not password or not to:
        raise ValueError("Incomplete SMTP configuration")
    mail = EmailMessage()
    mail["From"] = os.getenv("EMAIL_FROM") or username
    mail["To"] = ", ".join(to)
    mail["Subject"] = subject
    dashboard = os.getenv("DASHBOARD_URL")
    mail.set_content(body + (f"\nDashboard: {dashboard}" if dashboard else ""))
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(username, password)
        refused = server.send_message(mail)
        if refused:
            raise ValueError("Some recipients were refused")
