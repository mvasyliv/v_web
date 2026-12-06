from pathlib import Path

import pytest

from v_web.settings import DEFAULT_BASE_URL, Settings, SettingsError, load_settings


def test_defaults_are_a_safe_local_development_setup() -> None:
    settings = load_settings({})

    assert settings.base_url == DEFAULT_BASE_URL
    assert settings.email_backend == "file"
    assert settings.outbox_dir == Path("data/outbox")
    assert settings.erasure_enabled is False


@pytest.mark.parametrize(("value", "expected"), [("0", False), ("1", True)])
def test_erasure_setting_is_explicitly_configured(value: str, expected: bool) -> None:
    assert load_settings({"V_WEB_ERASURE_ENABLED": value}).erasure_enabled is expected


def test_invalid_erasure_setting_is_rejected() -> None:
    with pytest.raises(SettingsError, match="V_WEB_ERASURE_ENABLED"):
        load_settings({"V_WEB_ERASURE_ENABLED": "yes"})


def test_environment_values_are_loaded_and_normalized() -> None:
    settings = load_settings(
        {
            "V_WEB_BASE_URL": " https://Example.com/ ",
            "V_WEB_EMAIL_BACKEND": "SMTP",
            "V_WEB_EMAIL_FROM": "no-reply@example.com",
            "V_WEB_SMTP_HOST": "smtp.example.com",
            "V_WEB_SMTP_PORT": "465",
            "V_WEB_SMTP_USERNAME": "mailer",
            "V_WEB_SMTP_PASSWORD": "s3cret-value",
            "V_WEB_SMTP_SECURITY": "SSL",
        }
    )

    assert settings.base_url == "https://Example.com"
    assert settings.email_backend == "smtp"
    assert settings.smtp_port == 465
    assert settings.smtp_security == "ssl"
    assert "s3cret-value" not in repr(settings)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://example.com",
        "ftp://localhost",
        "localhost:8000",
        "https://",
        "https://user:pass@example.com",
        "https://example.com/app",
        "https://example.com/?x=1",
        "https://example.com/#top",
        "https://example.com:notaport",
    ],
)
def test_unsafe_base_urls_are_rejected(base_url: str) -> None:
    with pytest.raises(SettingsError):
        Settings(
            base_url=base_url,
            email_backend="smtp",
            smtp_host="smtp.example.com",
            email_from="no-reply@example.com",
        )


@pytest.mark.parametrize(
    "base_url", ["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"]
)
def test_plain_http_is_allowed_only_for_loopback(base_url: str) -> None:
    assert Settings(base_url=base_url).base_url == base_url


def test_file_backend_is_refused_for_a_public_origin() -> None:
    with pytest.raises(SettingsError, match="local development"):
        Settings(base_url="https://example.com", email_backend="file")


@pytest.mark.parametrize(
    "overrides",
    [
        {"smtp_host": None},
        {"email_from": "no-reply@localhost"},
        {"smtp_username": "mailer"},
        {"smtp_password": "secret"},
        {"smtp_security": "none"},
        {"smtp_security": "tls1"},
    ],
)
def test_incomplete_or_unsafe_smtp_settings_are_rejected(overrides: dict[str, object]) -> None:
    values: dict[str, object] = {
        "base_url": "https://example.com",
        "email_backend": "smtp",
        "email_from": "no-reply@example.com",
        "smtp_host": "smtp.example.com",
    } | overrides

    with pytest.raises(SettingsError):
        Settings(**values)  # type: ignore[arg-type]


def test_cleartext_smtp_is_allowed_for_a_loopback_host() -> None:
    settings = Settings(
        email_backend="smtp",
        email_from="no-reply@example.com",
        smtp_host="localhost",
        smtp_port=1025,
        smtp_security="none",
    )

    assert settings.smtp_security == "none"


@pytest.mark.parametrize(
    "sender", ["", "no-reply", "A <a@example.com>", "a@example.com\nBcc: x@y.z"]
)
def test_sender_address_must_be_plain(sender: str) -> None:
    with pytest.raises(SettingsError):
        Settings(email_from=sender)


@pytest.mark.parametrize("port", ["abc", "0", "70000", "-1"])
def test_invalid_smtp_port_is_rejected(port: str) -> None:
    with pytest.raises(SettingsError, match="V_WEB_SMTP_PORT"):
        load_settings({"V_WEB_SMTP_PORT": port})


def test_unknown_email_backend_is_rejected() -> None:
    with pytest.raises(SettingsError, match="V_WEB_EMAIL_BACKEND"):
        load_settings({"V_WEB_EMAIL_BACKEND": "console"})
