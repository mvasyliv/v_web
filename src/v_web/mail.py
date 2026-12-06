import logging
import os
import secrets
import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from v_web.models.types import utc_now
from v_web.settings import Settings

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 10


class EmailSender(Protocol):
    def send(self, message: EmailMessage) -> None: ...


class FileEmailSender:
    """Development backend that writes each message to an `.eml` file.

    Nothing is delivered. The files contain verification links, so the
    directory must stay out of version control and out of production.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def send(self, message: EmailMessage) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        name = f"{utc_now():%Y%m%dT%H%M%S%fZ}-{secrets.token_hex(4)}.eml"
        path = self._directory / name
        # Messages hold single-use links, so keep them private to the current user.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(message.as_bytes())


class SmtpEmailSender:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host:
            raise ValueError("An SMTP host is required.")
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._username = settings.smtp_username
        self._password = settings.smtp_password
        self._security = settings.smtp_security

    def send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        if self._security == "ssl":
            connection: smtplib.SMTP = smtplib.SMTP_SSL(
                self._host, self._port, timeout=SMTP_TIMEOUT_SECONDS, context=context
            )
        else:
            connection = smtplib.SMTP(self._host, self._port, timeout=SMTP_TIMEOUT_SECONDS)
        with connection:
            if self._security == "starttls":
                connection.starttls(context=context)
            if self._username and self._password:
                connection.login(self._username, self._password)
            connection.send_message(message)


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_backend == "smtp":
        return SmtpEmailSender(settings)
    logger.warning(
        "The file email backend is active: messages are written to %s and not delivered.",
        settings.outbox_dir,
    )
    return FileEmailSender(settings.outbox_dir)


def _fits_7bit(body: str) -> bool:
    return body.isascii() and all(len(line) <= 998 for line in body.splitlines())


def build_verification_message(settings: Settings, *, email: str, token: str) -> EmailMessage:
    link = f"{settings.base_url}/register/verify?token={token}"
    message = EmailMessage()
    message["Subject"] = "Confirm your email address"
    message["From"] = settings.email_from
    message["To"] = email
    body = (
        "Someone used this email address to register with v_web.\n\n"
        "To confirm that the address is yours, open the link below and enter the "
        "password chosen during registration:\n\n"
        f"{link}\n\n"
        "The link expires 24 hours after it was sent and works only once. Opening "
        "it does not confirm anything until you submit the form.\n\n"
        "If you did not register, ignore this message; nothing will be activated.\n"
    )
    # Quoted-printable would soft-wrap the link; plain 7bit keeps it intact in raw messages.
    message.set_content(body, cte="7bit" if _fits_7bit(body) else None)
    return message


def build_invitation_message(settings: Settings, *, email: str, token: str) -> EmailMessage:
    link = f"{settings.base_url}/invitation/accept?token={token}"
    message = EmailMessage()
    message["Subject"] = "Finish setting up your v_web account"
    message["From"] = settings.email_from
    message["To"] = email
    body = (
        "A v_web client account is waiting to be set up for this email address.\n\n"
        "To finish, open the link below and choose your own password:\n\n"
        f"{link}\n\n"
        "The link expires 24 hours after it was sent and works only once. Opening "
        "it does not change anything until you submit the form. Only the most "
        "recent invitation works.\n\n"
        "If you did not expect this message, ignore it; nothing will be activated.\n"
    )
    message.set_content(body, cte="7bit" if _fits_7bit(body) else None)
    return message


def build_password_reset_message(
    settings: Settings, *, email: str, token: str
) -> EmailMessage:
    link = f"{settings.base_url}/password-recovery/reset?token={token}"
    message = EmailMessage()
    message["Subject"] = "Reset your v_web password"
    message["From"] = settings.email_from
    message["To"] = email
    body = (
        "A password reset was requested for this v_web account.\n\n"
        "To choose a new password, open the link below:\n\n"
        f"{link}\n\n"
        "The link expires 24 hours after it was sent and works only once. Opening "
        "it does not change the password or revoke your current sessions.\n\n"
        "If you did not request this reset, ignore this message. Your password "
        "and sessions will not change.\n"
    )
    message.set_content(body, cte="7bit" if _fits_7bit(body) else None)
    return message


def build_email_change_message(
    settings: Settings, *, email: str, token: str
) -> EmailMessage:
    link = f"{settings.base_url}/email-change/verify?token={token}"
    message = EmailMessage()
    message["Subject"] = "Confirm your new v_web email address"
    message["From"] = settings.email_from
    message["To"] = email
    body = (
        "A change to the email address on your v_web client account was requested.\n\n"
        "To confirm that this address belongs to you, open the link below:\n\n"
        f"{link}\n\n"
        "The link expires 24 hours after it was sent and works only once. Opening "
        "it does not change your address or revoke sessions until you submit the "
        "confirmation form.\n\n"
        "If you did not request this change, ignore this message.\n"
    )
    message.set_content(body, cte="7bit" if _fits_7bit(body) else None)
    return message


def _send_quietly(
    sender: EmailSender, message_factory: Callable[[], EmailMessage], kind: str
) -> None:
    """Send a message built by `message_factory`; delivery failures are logged anonymously.

    Only `OSError` (socket, TLS, file, and `smtplib.SMTPException` failures) and `ValueError`
    (a message that cannot be built or encoded) count as delivery failures. Other exceptions
    are programming errors and propagate so they are not hidden behind a one-line log entry.
    """
    try:
        sender.send(message_factory())
    except (OSError, ValueError) as error:
        # Delivery problems must not fail the request or reveal whether an account exists.
        logger.error("%s email could not be sent (%s).", kind, type(error).__name__)


def send_verification_email(
    sender: EmailSender, settings: Settings, *, email: str, token: str
) -> None:
    """Send the verification link; delivery failures are logged without addresses or links."""
    _send_quietly(
        sender,
        lambda: build_verification_message(settings, email=email, token=token),
        "Verification",
    )


def send_invitation_email(
    sender: EmailSender, settings: Settings, *, email: str, token: str
) -> None:
    """Send the invitation link; delivery failures are logged without addresses or links."""
    _send_quietly(
        sender,
        lambda: build_invitation_message(settings, email=email, token=token),
        "Invitation",
    )


def send_password_reset_email(
    sender: EmailSender, settings: Settings, *, email: str, token: str
) -> None:
    """Send the password-reset link without logging the address or token."""
    _send_quietly(
        sender,
        lambda: build_password_reset_message(settings, email=email, token=token),
        "Password reset",
    )


def send_email_change_email(
    sender: EmailSender, settings: Settings, *, email: str, token: str
) -> None:
    """Send the email-change link without logging the address or token."""
    _send_quietly(
        sender,
        lambda: build_email_change_message(settings, email=email, token=token),
        "Email change",
    )
