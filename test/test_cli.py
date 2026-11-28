import io
import tomllib
from pathlib import Path

import pytest
from sqlmodel import Session, select

from v_web import cli
from v_web.models import Identity, IdentityRole
from v_web.passwords import verify_password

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
