import argparse
import getpass
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from v_web.database import create_database_engine, get_database_path
from v_web.email_address import InvalidEmailError
from v_web.erasure import count_due_clients, erase_due_clients
from v_web.invitation import (
    ClientInvitationError,
    InvitationRequest,
    create_client_by_owner,
    reissue_invitation,
)
from v_web.mail import EmailSender, build_email_sender, build_invitation_message
from v_web.owner import OwnerCreationError, create_owner
from v_web.passwords import InvalidPasswordError
from v_web.schemas import ClientCreate
from v_web.settings import Settings, SettingsError, load_settings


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
    client = commands.add_parser(
        "create-client",
        allow_abbrev=False,
        help="Create a client and email the account invitation.",
        description=(
            "Create a client record as the site owner and email an invitation to its "
            "address. The client chooses their own password through the invitation link; "
            "no password is accepted here."
        ),
    )
    client.add_argument("--name", required=True, help="Client name.")
    client.add_argument("--email", required=True, help="Client email; the invitation goes here.")
    client.add_argument("--phone", help="Optional phone number.")
    client.add_argument("--company", help="Optional company name.")
    resend = commands.add_parser(
        "resend-invitation",
        allow_abbrev=False,
        help="Issue and email a new invitation to an unclaimed client.",
        description=(
            "Send a new invitation to a client who has not claimed the account yet. "
            "Every earlier invitation stops working."
        ),
    )
    resend.add_argument("--email", required=True, help="Email of the unclaimed client.")
    cleanup = commands.add_parser(
        "erase-due-clients",
        allow_abbrev=False,
        help="Preview or erase clients past the approved retention deadline.",
        description=(
            "Preview due clients by default. Pass --apply only after legal retention "
            "review and backup/restore safeguards are configured, and set "
            "V_WEB_ERASURE_ENABLED=1."
        ),
    )
    cleanup.add_argument(
        "--apply",
        action="store_true",
        help="Erase all currently due clients; the operation is transactional.",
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


@contextmanager
def _database_session(database_path: Path) -> Iterator[Session]:
    engine = create_database_engine(database_path)
    try:
        with Session(engine) as session:
            yield session
    except OperationalError as error:
        if "no such table" in str(error.orig):
            raise CommandError(
                "The database schema is not up to date. "
                "Run 'uv run --locked alembic upgrade head'."
            ) from None
        raise
    finally:
        engine.dispose()


def _create_owner(database_path: Path, email: str, password: SecretStr) -> str:
    with _database_session(database_path) as session:
        identity = create_owner(session, email=email, password=password)
        return str(identity.email)


def _prepare_delivery() -> tuple[Settings, EmailSender]:
    # Resolved before any database write, so a bad configuration changes nothing.
    try:
        settings = load_settings()
        return settings, build_email_sender(settings)
    except SettingsError as error:
        raise CommandError(str(error)) from None


def _deliver_invitation(
    settings: Settings, sender: EmailSender, request: InvitationRequest, *, retry: str
) -> None:
    try:
        sender.send(build_invitation_message(settings, email=request.email, token=request.token))
    except (OSError, ValueError) as error:
        # The link is never printed: it is a credential, and the next issue revokes it.
        raise CommandError(
            f"The invitation email could not be sent ({type(error).__name__}). {retry}"
        ) from None


def _create_client(arguments: argparse.Namespace) -> str:
    try:
        data = ClientCreate.model_validate(
            {
                "name": arguments.name,
                "email": arguments.email,
                "phone": arguments.phone,
                "company": arguments.company,
            }
        )
    except ValidationError as error:
        fields = sorted({str(item["loc"][0]) for item in error.errors() if item["loc"]})
        raise CommandError(f"Invalid input for: {', '.join(fields) or 'the request'}.") from None
    database_path = _require_database()
    settings, sender = _prepare_delivery()
    with _database_session(database_path) as session:
        request = create_client_by_owner(session, data)
    _deliver_invitation(
        settings,
        sender,
        request,
        retry=(
            "The client was created; fix the delivery settings, then run "
            f"'v-web resend-invitation --email {request.email}'."
        ),
    )
    return (
        f"Created the client {request.email} and sent the invitation "
        f"(email backend: {settings.email_backend})."
    )


def _resend_invitation(arguments: argparse.Namespace) -> str:
    database_path = _require_database()
    settings, sender = _prepare_delivery()
    with _database_session(database_path) as session:
        request = reissue_invitation(session, arguments.email)
    _deliver_invitation(
        settings,
        sender,
        request,
        retry="The new invitation was issued but not delivered; run the command again.",
    )
    return (
        f"Sent a new invitation to {request.email}; earlier invitations no longer work "
        f"(email backend: {settings.email_backend})."
    )


def _erase_due_clients(arguments: argparse.Namespace) -> str:
    if arguments.apply and os.environ.get("V_WEB_ERASURE_ENABLED", "0") != "1":
        raise CommandError(
            "Erasure is disabled. Complete the legal-retention and backup/restore "
            "review, then set V_WEB_ERASURE_ENABLED=1."
        )
    database_path = _require_database()
    with _database_session(database_path) as session, session.begin():
        if arguments.apply:
            due = count_due_clients(session)
            erased = erase_due_clients(session)
            remaining = due - erased
            return (
                f"Erased {erased} of {due} due client record(s); "
                f"{remaining} remain pending recheck."
            )
        due = count_due_clients(session)
    return f"{due} client record(s) are due for erasure; no data was changed."


def _run_create_owner(arguments: argparse.Namespace) -> str:
    database_path = _require_database()
    password = _read_password(arguments.password_stdin)
    email = _create_owner(database_path, arguments.email, password)
    return f"Created the owner account for {email}."


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        if arguments.command == "create-owner":
            message = _run_create_owner(arguments)
        elif arguments.command == "create-client":
            message = _create_client(arguments)
        elif arguments.command == "resend-invitation":
            message = _resend_invitation(arguments)
        else:
            message = _erase_due_clients(arguments)
    except (
        CommandError,
        OwnerCreationError,
        ClientInvitationError,
        InvalidEmailError,
        InvalidPasswordError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
