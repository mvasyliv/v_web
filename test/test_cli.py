import io
import tomllib
from email.message import EmailMessage
from pathlib import Path

import pytest
from sqlmodel import Session, select

from v_web import cli
from v_web.invitation import InvalidInvitationError, accept_invitation
from v_web.models import AccountStatus, AuthToken, Client, Identity, IdentityRole
from v_web.passwords import verify_password
from v_web.tokens import digest_token

from .conftest import RecordingEmailSender

PASSWORD = "correct horse battery staple"
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def pipe_password(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def stored_owners(session: Session) -> list[Identity]:
    session.expire_all()
    return list(session.exec(select(Identity)).all())


def test_console_script_is_declared() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]

    assert project["scripts"]["v-web"] == "v_web.cli:main"


def test_creates_the_owner_from_standard_input(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe_password(monkeypatch, PASSWORD + "\n")

    status = cli.main(["create-owner", "--email", "Owner@Example.com", "--password-stdin"])

    output = capsys.readouterr()
    assert status == 0
    assert output.out == "Created the owner account for owner@example.com.\n"
    assert output.err == ""
    (owner,) = stored_owners(session)
    assert owner.role is IdentityRole.OWNER
    assert owner.email == "owner@example.com"
    assert verify_password(PASSWORD, owner.password_hash)
    assert PASSWORD not in output.out
    assert owner.password_hash is not None
    assert owner.password_hash not in output.out


def test_only_the_line_ending_is_removed_from_the_password(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    padded = f"  {PASSWORD} "
    pipe_password(monkeypatch, padded + "\r\n")

    assert cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"]) == 0

    (owner,) = stored_owners(session)
    assert verify_password(padded, owner.password_hash)
    assert not verify_password(PASSWORD, owner.password_hash)


def test_prompts_for_the_password_twice(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []
    answers = iter([PASSWORD, PASSWORD])

    def fake_getpass(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr(cli.getpass, "getpass", fake_getpass)

    assert cli.main(["create-owner", "--email", "owner@example.com"]) == 0

    assert len(prompts) == 2
    (owner,) = stored_owners(session)
    assert verify_password(PASSWORD, owner.password_hash)


def test_mismatched_confirmation_creates_nothing(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter([PASSWORD, PASSWORD + "!"])
    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: next(answers))

    status = cli.main(["create-owner", "--email", "owner@example.com"])

    assert status == 1
    assert "do not match" in capsys.readouterr().err
    assert stored_owners(session) == []


def test_requires_a_terminal_unless_the_password_is_piped(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe_password(monkeypatch, "")

    status = cli.main(["create-owner", "--email", "owner@example.com"])

    assert status == 1
    assert "--password-stdin" in capsys.readouterr().err
    assert stored_owners(session) == []


def test_empty_standard_input_is_refused(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe_password(monkeypatch, "")

    status = cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"])

    assert status == 1
    assert "No password" in capsys.readouterr().err
    assert stored_owners(session) == []


@pytest.mark.parametrize(
    ("email", "password", "message"),
    [
        ("not-an-email", PASSWORD, "@-sign"),
        ("owner@example.com", "too short", "15 to 128 characters"),
    ],
)
def test_invalid_input_is_reported_without_echoing_the_password(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    email: str,
    password: str,
    message: str,
) -> None:
    pipe_password(monkeypatch, password + "\n")

    status = cli.main(["create-owner", "--email", email, "--password-stdin"])

    error = capsys.readouterr().err
    assert status == 1
    assert message in error
    assert password not in error
    assert stored_owners(session) == []


def test_a_second_owner_is_refused(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pipe_password(monkeypatch, PASSWORD + "\n")
    assert cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"]) == 0
    capsys.readouterr()

    pipe_password(monkeypatch, "another long password\n")
    status = cli.main(["create-owner", "--email", "other@example.com", "--password-stdin"])

    assert status == 1
    assert "already exists" in capsys.readouterr().err
    (owner,) = stored_owners(session)
    assert owner.email == "owner@example.com"


def test_a_missing_database_is_not_created(
    database_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = database_path.parent / "missing" / "v_web.sqlite3"
    monkeypatch.setenv("V_WEB_DATABASE_PATH", str(missing))
    pipe_password(monkeypatch, PASSWORD + "\n")

    status = cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"])

    assert status == 1
    assert "alembic upgrade head" in capsys.readouterr().err
    assert not missing.parent.exists()


def test_an_unmigrated_database_points_to_the_migration_command(
    database_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database_path.touch()
    pipe_password(monkeypatch, PASSWORD + "\n")

    status = cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"])

    assert status == 1
    assert "alembic upgrade head" in capsys.readouterr().err


def test_the_email_option_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["create-owner"])

    assert exit_info.value.code == 2
    assert "--email" in capsys.readouterr().err


def test_the_password_cannot_be_passed_as_an_argument() -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["create-owner", "--email", "owner@example.com", "--password", PASSWORD])

    assert exit_info.value.code == 2


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> RecordingEmailSender:
    sender = RecordingEmailSender()
    monkeypatch.setattr(cli, "build_email_sender", lambda _settings: sender)
    return sender


def stored_clients(session: Session) -> list[Client]:
    session.expire_all()
    return list(session.exec(select(Client)).all())


def stored_tokens(session: Session) -> list[AuthToken]:
    session.expire_all()
    return list(session.exec(select(AuthToken).order_by(AuthToken.id)).all())  # type: ignore[arg-type]


def test_create_client_stores_the_record_and_sends_the_invitation(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    status = cli.main(
        [
            "create-client",
            "--name",
            "Alice",
            "--email",
            " Alice@Example.COM ",
            "--phone",
            "+380 44 123 45 67",
            "--company",
            "Acme",
        ]
    )

    output = capsys.readouterr()
    assert status == 0
    assert output.err == ""
    assert output.out == (
        "Created the client alice@example.com and sent the invitation (email backend: file).\n"
    )
    [client] = stored_clients(session)
    assert (client.name, client.email, client.company) == ("Alice", "alice@example.com", "Acme")
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    [identity] = session.exec(select(Identity)).all()
    assert identity.password_hash is None
    [message] = recorder.messages
    assert message["To"] == "alice@example.com"
    assert "/invitation/accept?token=" in recorder.link()
    token = recorder.token()
    assert token not in output.out
    [stored] = stored_tokens(session)
    assert stored.token_digest == digest_token(token)


def test_the_invitation_link_completes_the_claim(
    session: Session, recorder: RecordingEmailSender
) -> None:
    assert cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"]) == 0

    accept_invitation(session, recorder.token(), PASSWORD)

    [identity] = session.exec(select(Identity)).all()
    session.refresh(identity)
    assert verify_password(PASSWORD, identity.password_hash)


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        (["--name", "  ", "--email", "alice@example.com"], "name"),
        (["--name", "Alice", "--email", "not-an-email"], "email"),
        (["--name", "Alice", "--email", "alice@example.com", "--phone", "call me"], "phone"),
        (["--name", "Alice", "--email", "alice@example.com", "--company", "c" * 201], "company"),
    ],
)
def test_create_client_rejects_invalid_input_without_echoing_it(
    session: Session,
    recorder: RecordingEmailSender,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    field: str,
) -> None:
    status = cli.main(["create-client", *arguments])

    error = capsys.readouterr().err
    assert status == 1
    assert error == f"Error: Invalid input for: {field}.\n"
    assert stored_clients(session) == []
    assert recorder.messages == []


def test_create_client_refuses_an_existing_email(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"]) == 0
    capsys.readouterr()

    status = cli.main(["create-client", "--name", "Other", "--email", "ALICE@example.com"])

    assert status == 1
    assert "already in use" in capsys.readouterr().err
    assert [client.name for client in stored_clients(session)] == ["Alice"]
    assert len(recorder.messages) == 1


def test_create_client_refuses_the_owner_email(
    session: Session,
    recorder: RecordingEmailSender,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pipe_password(monkeypatch, PASSWORD + "\n")
    assert cli.main(["create-owner", "--email", "owner@example.com", "--password-stdin"]) == 0
    capsys.readouterr()

    status = cli.main(["create-client", "--name", "Alice", "--email", "owner@example.com"])

    assert status == 1
    assert "already in use" in capsys.readouterr().err
    assert stored_clients(session) == []
    assert recorder.messages == []


def test_create_client_reports_a_failed_delivery_and_keeps_the_record(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Failing:
        def send(self, message: EmailMessage) -> None:
            raise ConnectionRefusedError("smtp.example.com refused alice@example.com")

    monkeypatch.setattr(cli, "build_email_sender", lambda _settings: Failing())

    status = cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"])

    output = capsys.readouterr()
    assert status == 1
    assert output.out == ""
    assert "ConnectionRefusedError" in output.err
    assert "resend-invitation --email alice@example.com" in output.err
    assert "smtp.example.com" not in output.err
    [client] = stored_clients(session)
    assert client.email == "alice@example.com"
    assert len(stored_tokens(session)) == 1


def test_create_client_checks_the_delivery_settings_before_writing(
    session: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("V_WEB_EMAIL_BACKEND", "smtp")
    monkeypatch.delenv("V_WEB_SMTP_HOST", raising=False)

    status = cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"])

    assert status == 1
    assert "V_WEB_SMTP_HOST" in capsys.readouterr().err
    assert stored_clients(session) == []


def test_create_client_needs_a_migrated_database(
    database_path: Path,
    recorder: RecordingEmailSender,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_path.touch()

    status = cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"])

    assert status == 1
    assert "alembic upgrade head" in capsys.readouterr().err
    assert recorder.messages == []


def test_create_client_does_not_create_a_missing_database(
    database_path: Path,
    recorder: RecordingEmailSender,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = database_path.parent / "missing" / "v_web.sqlite3"
    monkeypatch.setenv("V_WEB_DATABASE_PATH", str(missing))

    status = cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"])

    assert status == 1
    assert "alembic upgrade head" in capsys.readouterr().err
    assert not missing.parent.exists()


def test_resend_invitation_replaces_the_earlier_one(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"]) == 0
    capsys.readouterr()

    status = cli.main(["resend-invitation", "--email", " ALICE@example.com "])

    output = capsys.readouterr()
    assert status == 0
    assert output.out == (
        "Sent a new invitation to alice@example.com; earlier invitations no longer work "
        "(email backend: file).\n"
    )
    first, second = recorder.token(0), recorder.token(1)
    assert first != second
    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, first, PASSWORD)
    accept_invitation(session, second, PASSWORD)
    assert second not in output.out


def test_resend_invitation_reports_an_unknown_client(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    status = cli.main(["resend-invitation", "--email", "nobody@example.com"])

    assert status == 1
    assert "No client has this email address." in capsys.readouterr().err
    assert recorder.messages == []


def test_resend_invitation_refuses_a_claimed_account(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-client", "--name", "Alice", "--email", "alice@example.com"]) == 0
    accept_invitation(session, recorder.token(), PASSWORD)
    capsys.readouterr()

    status = cli.main(["resend-invitation", "--email", "alice@example.com"])

    assert status == 1
    assert "already claimed" in capsys.readouterr().err
    assert len(recorder.messages) == 1


def test_resend_invitation_rejects_an_invalid_email(
    session: Session, recorder: RecordingEmailSender, capsys: pytest.CaptureFixture[str]
) -> None:
    status = cli.main(["resend-invitation", "--email", "not-an-email"])

    assert status == 1
    assert "@-sign" in capsys.readouterr().err
    assert recorder.messages == []


@pytest.mark.parametrize("command", ["create-client", "resend-invitation"])
def test_client_commands_never_accept_a_password(command: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([command, "--name", "Alice", "--email", "a@example.com", "--password", PASSWORD])

    assert exit_info.value.code == 2
