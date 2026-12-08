"""Outgoing e-mail: the out-of-band channel for the second factor and account recovery."""

import logging
import smtplib
from email.message import EmailMessage
from typing import Protocol

from app.core.config import settings

logger = logging.getLogger(__name__)


class Mailer(Protocol):
    def send(self, *, to: str, subject: str, body: str) -> None: ...


class SmtpMailer:
    def send(self, *, to: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = settings.mail_from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)

        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
        # Never log the body: it contains one-time codes.
        logger.info("E-mail sent | subject=%s", subject)


class DisabledMailer:
    def send(self, *, to: str, subject: str, body: str) -> None:
        logger.warning("SMTP_HOST is not configured, e-mail is NOT delivered | subject=%s", subject)


def get_mailer() -> Mailer:
    return SmtpMailer() if settings.smtp_host else DisabledMailer()
