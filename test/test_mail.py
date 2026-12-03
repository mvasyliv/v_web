import logging
import smtplib
import stat
from email import message_from_bytes
from email.message import EmailMessage
from pathlib import Path

import pytest

from v_web.mail import (
    FileEmailSender,
    SmtpEmailSender,
    build_email_sender,
    build_invitation_message,
    build_verification_message,
    send_invitation_email,
    build_password_reset_message,
    send_password_reset_email,
    send_verification_email,
)
from v_web.settings import Settings

TOKEN = "T" * 43


def _smtp_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "base_url": "https://example.com",
        "email_backend": "smtp",
        "email_from": "no-reply@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_username": "mailer",
        "smtp_password": "mail-secret",
    } | overrides
    return Settings(**values)  # type: ignore[arg-type]


def test_verification_message_links_to_the_trusted_origin() -> None:
    settings = _smtp_settings()

    message = build_verification_message(settings, email="alice@example.com", token=TOKEN)

    assert message["To"] == "alice@example.com"
    assert message["From"] == "no-reply@example.com"
    body = message.get_content()
    assert f"https://example.com/register/verify?token={TOKEN}" in body
    assert "24 hours" in body
    assert "password" in body


def test_file_sender_writes_private_eml_files(tmp_path: Path) -> None:
    sender = FileEmailSender(tmp_path / "outbox")
    message = build_verification_message(Settings(), email="alice@example.com", token=TOKEN)

    sender.send(message)
    sender.send(message)

    files = sorted((tmp_path / "outbox").glob("*.eml"))
    assert len(files) == 2
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    parsed = message_from_bytes(files[0].read_bytes())
    assert parsed["To"] == "alice@example.com"
    assert f"http://localhost:8000/register/verify?token={TOKEN}" in files[0].read_text()


def test_default_backend_is_the_file_sender(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        sender = build_email_sender(Settings(outbox_dir=Path("somewhere")))

    assert isinstance(sender, FileEmailSender)
    assert "not delivered" in caplog.text


class _FakeSmtp:
    instances: list["_FakeSmtp"] = []

    def __init__(self, host: str, port: int, *, timeout: float, context: object = None) -> None:
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.calls: list[str] = []
        self.sent: list[EmailMessage] = []
        _FakeSmtp.instances.append(self)

    def __enter__(self) -> "_FakeSmtp":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.calls.append("quit")

    def starttls(self, *, context: object) -> None:
        self.calls.append("starttls")

    def login(self, username: str, password: str) -> None:
        self.calls.append(f"login:{username}:{password}")

    def send_message(self, message: EmailMessage) -> None:
        self.calls.append("send")
        self.sent.append(message)


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSmtp]:
    _FakeSmtp.instances = []
    monkeypatch.setattr(smtplib, "SMTP", _FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSmtp)
    return _FakeSmtp


def _message() -> EmailMessage:
    return build_verification_message(_smtp_settings(), email="alice@example.com", token=TOKEN)


def test_smtp_sender_upgrades_with_starttls_before_login(fake_smtp: type[_FakeSmtp]) -> None:
    SmtpEmailSender(_smtp_settings()).send(_message())

    [connection] = fake_smtp.instances
    assert (connection.host, connection.port, connection.timeout) == ("smtp.example.com", 587, 10)
    assert connection.calls == ["starttls", "login:mailer:mail-secret", "send", "quit"]
    assert connection.context is None


def test_smtp_sender_supports_implicit_tls(fake_smtp: type[_FakeSmtp]) -> None:
    SmtpEmailSender(_smtp_settings(smtp_security="ssl", smtp_port=465)).send(_message())

    [connection] = fake_smtp.instances
    assert connection.port == 465
    assert connection.context is not None
    assert connection.calls == ["login:mailer:mail-secret", "send", "quit"]


def test_smtp_sender_skips_login_without_credentials(fake_smtp: type[_FakeSmtp]) -> None:
    sender = SmtpEmailSender(_smtp_settings(smtp_username=None, smtp_password=None))

    sender.send(_message())

    assert fake_smtp.instances[0].calls == ["starttls", "send", "quit"]


def test_send_failures_are_logged_without_addresses_or_links(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Failing:
        def send(self, message: EmailMessage) -> None:
            raise smtplib.SMTPRecipientsRefused({"alice@example.com": (550, b"no")})

    with caplog.at_level(logging.DEBUG):
        send_verification_email(Failing(), _smtp_settings(), email="alice@example.com", token=TOKEN)

    assert "SMTPRecipientsRefused" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert TOKEN not in caplog.text


def test_password_reset_message_uses_reset_route_and_hides_nothing_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _smtp_settings()
    message = build_password_reset_message(
        settings,
        email="alice@example.com",
        token=TOKEN,
    )
    assert f"https://example.com/password-recovery/reset?token={TOKEN}" in (
        message.get_content()
    )

    class Failing:
        def send(self, message: EmailMessage) -> None:
            raise smtplib.SMTPRecipientsRefused({"alice@example.com": (550, b"no")})

    with caplog.at_level(logging.DEBUG):
        send_password_reset_email(Failing(), settings, email="alice@example.com", token=TOKEN)

    assert "Password reset email could not be sent" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert TOKEN not in caplog.text


def test_unencodable_messages_are_logged_like_delivery_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Unencodable:
        def send(self, message: EmailMessage) -> None:
            raise UnicodeEncodeError("ascii", "alice@example.com", 0, 1, "ordinal not in range")

    with caplog.at_level(logging.DEBUG):
        send_verification_email(
            Unencodable(), _smtp_settings(), email="alice@example.com", token=TOKEN
        )

    assert "UnicodeEncodeError" in caplog.text
    assert "alice@example.com" not in caplog.text


def test_programming_errors_are_not_swallowed() -> None:
    class Broken:
        def send(self, message: EmailMessage) -> None:
            raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        send_verification_email(Broken(), _smtp_settings(), email="alice@example.com", token=TOKEN)


def test_invitation_message_links_to_the_acceptance_page() -> None:
    message = build_invitation_message(_smtp_settings(), email="alice@example.com", token=TOKEN)

    assert message["To"] == "alice@example.com"
    assert message["From"] == "no-reply@example.com"
    body = message.get_content()
    assert f"https://example.com/invitation/accept?token={TOKEN}" in body
    assert "24 hours" in body
    assert "password" in body


def test_invitation_failures_are_logged_without_addresses_or_links(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Failing:
        def send(self, message: EmailMessage) -> None:
            raise smtplib.SMTPRecipientsRefused({"alice@example.com": (550, b"no")})

    with caplog.at_level(logging.DEBUG):
        send_invitation_email(Failing(), _smtp_settings(), email="alice@example.com", token=TOKEN)

    assert "Invitation email could not be sent (SMTPRecipientsRefused)" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert TOKEN not in caplog.text
