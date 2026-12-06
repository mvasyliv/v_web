import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_OUTBOX_DIR = "data/outbox"
DEFAULT_EMAIL_FROM = "no-reply@localhost"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_EMAIL_BACKENDS = frozenset({"file", "smtp"})
_SMTP_SECURITY_MODES = frozenset({"starttls", "ssl", "none"})


class SettingsError(ValueError):
    """Raised when the environment configuration is missing or unsafe."""


@dataclass(frozen=True)
class Settings:
    """Deployment configuration read from environment variables.

    `base_url` is the trusted public origin used to build links in emails; it
    is never derived from request headers.
    """

    base_url: str = DEFAULT_BASE_URL
    email_backend: str = "file"
    email_from: str = DEFAULT_EMAIL_FROM
    outbox_dir: Path = Path(DEFAULT_OUTBOX_DIR)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = field(default=None, repr=False)
    smtp_security: str = "starttls"
    allow_local_http_cookie: bool = False
    erasure_enabled: bool = False

    def __post_init__(self) -> None:
        _validate_base_url(self.base_url)
        if self.allow_local_http_cookie and not (
            is_loopback_url(self.base_url) and urlsplit(self.base_url).scheme == "http"
        ):
            raise SettingsError("Insecure cookies require a local HTTP base URL.")
        if self.email_backend not in _EMAIL_BACKENDS:
            raise SettingsError("V_WEB_EMAIL_BACKEND must be 'file' or 'smtp'.")
        if not _is_plain_address(self.email_from):
            raise SettingsError("V_WEB_EMAIL_FROM must be a plain email address.")
        if self.smtp_security not in _SMTP_SECURITY_MODES:
            raise SettingsError("V_WEB_SMTP_SECURITY must be 'starttls', 'ssl', or 'none'.")
        if self.email_backend == "file" and not is_loopback_url(self.base_url):
            # The file backend stores verification links in plain files.
            raise SettingsError(
                "The 'file' email backend is for local development only; "
                "set V_WEB_EMAIL_BACKEND=smtp for a non-loopback V_WEB_BASE_URL."
            )
        if self.email_backend == "smtp":
            self._validate_smtp()

    def _validate_smtp(self) -> None:
        if not self.smtp_host:
            raise SettingsError("V_WEB_SMTP_HOST is required for the 'smtp' email backend.")
        if self.email_from == DEFAULT_EMAIL_FROM:
            raise SettingsError("V_WEB_EMAIL_FROM is required for the 'smtp' email backend.")
        if self.smtp_security == "none" and self.smtp_host.lower() not in _LOOPBACK_HOSTS:
            raise SettingsError(
                "V_WEB_SMTP_SECURITY=none is allowed only for a loopback SMTP host."
            )
        if bool(self.smtp_username) != bool(self.smtp_password):
            raise SettingsError("V_WEB_SMTP_USERNAME and V_WEB_SMTP_PASSWORD must be set together.")


def is_loopback_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in _LOOPBACK_HOSTS


def _is_plain_address(value: str) -> bool:
    local, separator, domain = value.partition("@")
    return bool(
        separator
        and local
        and domain
        and value == value.strip()
        and not any(char in value for char in '\r\n<>, ;"')
    )


def _validate_base_url(value: str) -> None:
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        _ = parts.port  # Raises ValueError for an invalid port.
    except ValueError as error:
        raise SettingsError("V_WEB_BASE_URL is not a valid URL.") from error
    if parts.scheme not in {"http", "https"} or not hostname:
        raise SettingsError("V_WEB_BASE_URL must be an http(s) URL with a host.")
    if parts.username or parts.password or parts.path not in {"", "/"}:
        raise SettingsError("V_WEB_BASE_URL must be a bare origin without credentials or path.")
    if parts.query or parts.fragment:
        raise SettingsError("V_WEB_BASE_URL must not contain a query or fragment.")
    if parts.scheme == "http" and hostname.lower() not in _LOOPBACK_HOSTS:
        raise SettingsError("V_WEB_BASE_URL must use https outside local development.")


def _optional(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name, "").strip()
    return value or None


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Build the settings from environment variables, failing on unsafe values."""
    source = os.environ if environ is None else environ
    try:
        port = int(source.get("V_WEB_SMTP_PORT", "587"))
    except ValueError as error:
        raise SettingsError("V_WEB_SMTP_PORT must be an integer.") from error
    if not 0 < port < 65536:
        raise SettingsError("V_WEB_SMTP_PORT must be between 1 and 65535.")
    base_url = source.get("V_WEB_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")
    local_cookie = source.get("V_WEB_ALLOW_LOCAL_HTTP_COOKIE", "0")
    if local_cookie not in {"0", "1"}:
        raise SettingsError("V_WEB_ALLOW_LOCAL_HTTP_COOKIE must be 0 or 1.")
    erasure_enabled = source.get("V_WEB_ERASURE_ENABLED", "0")
    if erasure_enabled not in {"0", "1"}:
        raise SettingsError("V_WEB_ERASURE_ENABLED must be 0 or 1.")
    return Settings(
        base_url=base_url,
        allow_local_http_cookie=local_cookie == "1",
        email_backend=source.get("V_WEB_EMAIL_BACKEND", "file").strip().lower(),
        email_from=source.get("V_WEB_EMAIL_FROM", DEFAULT_EMAIL_FROM).strip(),
        outbox_dir=Path(source.get("V_WEB_OUTBOX_DIR", DEFAULT_OUTBOX_DIR)).expanduser(),
        smtp_host=_optional(source, "V_WEB_SMTP_HOST"),
        smtp_port=port,
        smtp_username=_optional(source, "V_WEB_SMTP_USERNAME"),
        smtp_password=_optional(source, "V_WEB_SMTP_PASSWORD"),
        smtp_security=source.get("V_WEB_SMTP_SECURITY", "starttls").strip().lower(),
        erasure_enabled=erasure_enabled == "1",
    )
