"""Outbound email via SMTP (verification, password reset & transactional mail).

Works with any SMTP provider (Gmail app password, SendGrid, Mailgun, Resend
SMTP, Amazon SES, …) — configure SMTP_* in the environment. When SMTP is not
configured, sending is a no-op that logs the message (so flows stay testable in
development without an email account).
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    """True when enough SMTP settings are present to actually send mail."""
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password)


def send_email(to: str, subject: str, text: str, html: str | None = None) -> bool:
    """Send one email. Returns True if sent, False if skipped/failed.

    Never raises — callers treat email as best-effort so a mail outage can't
    break the request (e.g. the password-reset endpoint still responds 200).
    """
    if not is_configured():
        logger.warning(
            "SMTP not configured — email to %s NOT sent. Subject: %s", to, subject
        )
        return False

    msg = EmailMessage()
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    try:
        context = ssl.create_default_context()
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=15, context=context
            ) as server:
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                server.starttls(context=context)
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(msg)
        logger.info("Sent email to %s (%s)", to, subject)
        return True
    except Exception as exc:  # noqa: BLE001 — email is best-effort
        logger.error("Failed to send email to %s: %s", to, exc)
        return False


def send_password_reset(to: str, reset_link: str) -> bool:
    """Email a password-reset link. Falls back to logging the link when SMTP is
    unconfigured, so the flow can be completed in development."""
    subject = "Reset your Xelobot password"
    text = (
        "We received a request to reset your Xelobot password.\n\n"
        f"Reset it here (link expires in {settings.password_reset_expire_minutes} "
        f"minutes):\n{reset_link}\n\n"
        "If you didn't request this, you can safely ignore this email."
    )
    html = f"""\
<div style="font-family:system-ui,Segoe UI,Arial,sans-serif;max-width:480px;margin:auto">
  <p style="margin:0 0 20px;font-size:13px;font-weight:700;letter-spacing:.12em;
            text-transform:uppercase;color:#6C3BFF">Xelobot</p>
  <h2 style="margin:0 0 8px;color:#0B1024">Reset your password</h2>
  <p style="color:#475569">We received a request to reset your Xelobot password.</p>
  <p style="margin:24px 0">
    <a href="{reset_link}"
       style="background:#6C3BFF;color:#fff;padding:12px 20px;border-radius:8px;
              text-decoration:none;font-weight:600;display:inline-block">
      Reset password
    </a>
  </p>
  <p style="color:#64748b;font-size:13px">
    This link expires in {settings.password_reset_expire_minutes} minutes.
    If you didn't request it, you can safely ignore this email.
  </p>
  <p style="color:#94a3b8;font-size:12px;word-break:break-all">{reset_link}</p>
</div>"""
    sent = send_email(to, subject, text, html)
    if not sent:
        # Dev fallback: make the link discoverable in the server logs.
        logger.info("Password reset link for %s: %s", to, reset_link)
    return sent


def send_verification_otp(to: str, otp: str) -> bool:
    subject = "Verify your Xelobot email"
    expires = settings.email_verification_expire_minutes
    logo_url = f"{settings.frontend_url.rstrip('/')}/xelobot-logo.png"
    text = (
        "Welcome to Xelobot!\n\n"
        f"Your email verification code is {otp}.\n\n"
        f"This code expires in {expires} minutes.\n\n"
        "If you did not request this account, you can safely ignore this email."
    )
    html = f"""\
<div style="margin:0;padding:24px 12px;background:#f6f7fc;font-family:system-ui,Segoe UI,Arial,sans-serif">
  <div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e7e9f2;border-radius:18px;padding:32px">
    <img src="{logo_url}" alt="Xelobot" width="150" style="display:block;height:auto;max-width:150px;margin:0 0 24px">
    <p style="margin:0 0 10px;color:#6c3bff;font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase">Email verification</p>
    <h1 style="margin:0 0 12px;color:#0b1024;font-size:26px;line-height:1.2">Verify your email address</h1>
    <p style="margin:0 0 24px;color:#475569;font-size:15px;line-height:1.6">Use the code below to finish creating your Xelobot account.</p>
    <div style="margin:0 0 22px;padding:22px 16px;border:1px solid #ddd6fe;border-radius:14px;background:#f5f3ff;text-align:center">
      <div style="color:#0b1024;font-size:36px;font-weight:700;letter-spacing:.28em;line-height:1.2">{otp}</div>
    </div>
    <p style="margin:0 0 8px;color:#475569;font-size:14px;line-height:1.6">This code expires in <strong>{expires} minutes</strong>. Enter it on the verification page to activate your account.</p>
    <p style="margin:0;color:#64748b;font-size:13px;line-height:1.6">If you did not request this account, you can safely ignore this email. No account will be activated without this code.</p>
  </div>
</div>"""
    return send_email(to, subject, text, html)


def contact_recipient() -> str | None:
    """Mailbox that public contact-form messages are forwarded to."""
    return settings.contact_to_email or settings.smtp_from or settings.smtp_user


def send_contact_notification(*, name: str, email: str, message: str) -> bool:
    """Forward a contact-form submission to the team's mailbox.

    Best-effort by design: the message is already stored in the database before
    this runs, so returning False costs a notification, never the message. The
    submitter's address is set as Reply-To in spirit by putting it in the body —
    send_email() keeps the envelope simple, and a support inbox needs the
    address readable more than it needs a header.
    """
    to = contact_recipient()
    if not to:
        logger.warning(
            "No contact recipient configured — message from %s stored only", email
        )
        return False

    subject = f"Contact form: {name}"
    text = (
        f"From: {name} <{email}>\n\n"
        f"{message}\n\n"
        "— Sent from the Xelobot contact form."
    )
    html = f"""\
<div style="font-family:system-ui,Segoe UI,Arial,sans-serif;max-width:560px;margin:auto">
  <p style="margin:0 0 20px;font-size:13px;font-weight:700;letter-spacing:.12em;
            text-transform:uppercase;color:#6C3BFF">Xelobot</p>
  <h2 style="margin:0 0 4px;color:#0B1024">New contact-form message</h2>
  <p style="color:#475569;margin:0 0 20px">
    From <strong>{name}</strong> &lt;<a href="mailto:{email}">{email}</a>&gt;
  </p>
  <div style="white-space:pre-wrap;border-left:3px solid #6C3BFF;padding:4px 0 4px 16px;
              color:#0B1024">{message}</div>
</div>"""
    return send_email(to, subject, text, html)
