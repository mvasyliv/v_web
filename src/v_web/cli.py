import argparse
import getpass
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from v_web.database import create_database_engine, get_database_path
from v_web.email_address import InvalidEmailError
from v_web.owner import OwnerCreationError, create_owner
from v_web.passwords import InvalidPasswordError


class CommandError(Exception):
    """An expected failure reported to the operator without a traceback."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="v-web", description="v_web operator commands.", allow_abbrev=False
    )
    commands = parser.add_subparsers(dest="command", required=True)
    owner = commands.add_parser(
        "create-owner",
        allow_abbrev=False,
        help="Create the single site-owner account.",
        description=(
            "Create the site-owner account in the migrated development or production "
            "database. The password is never accepted as an argument or environment "
            "variable: enter it at the hidden prompt or pipe it through --password-stdin."
        ),
    )
    owner.add_argument("--email", required=True, help="Login email of the owner.")
    owner.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from the first line of standard input instead of prompting.",
    )
    return parser


def _read_password(from_stdin: bool) -> SecretStr:
    if from_stdin:
        line = sys.stdin.readline()
        if not line:
            raise CommandError("No password was provided on standard input.")
        # Only the line ending is removed; spaces belong to the password.
        return SecretStr(line.removesuffix("\n").removesuffix("\r"))
    if not sys.stdin.isatty():
        raise CommandError(
            "No terminal is available to prompt for a password; use --password-stdin."
        )
    password = getpass.getpass("Owner password: ")
    if getpass.getpass("Repeat the password: ") != password:
        raise CommandError("The passwords do not match.")
    return SecretStr(password)


def _require_database() -> Path:
    database_path = get_database_path()
    if not database_path.is_file():
        raise CommandError(
            f"The database {database_path} does not exist. Create it first with "
            "'uv run --locked alembic upgrade head'."
        )
    return database_path


def _create_owner(database_path: Path, email: str, password: SecretStr) -> str:
    engine = create_database_engine(database_path)
    try:
        with Session(engine) as session:
            identity = create_owner(session, email=email, password=password)
            return str(identity.email)
    except OperationalError as error:
        if "no such table" in str(error.orig):
            raise CommandError(
                "The database schema is not up to date. "
                "Run 'uv run --locked alembic upgrade head'."
            ) from None
        raise
    finally:
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        database_path = _require_database()
        password = _read_password(arguments.password_stdin)
        email = _create_owner(database_path, arguments.email, password)
    except (CommandError, OwnerCreationError, InvalidEmailError, InvalidPasswordError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Created the owner account for {email}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
