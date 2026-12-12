# Development database

The application uses SQLModel with a file-backed SQLite database. Alembic manages the schema; application startup does not create tables or run migrations.

## Location and startup

The default database is `data/v_web.sqlite3`, relative to the working directory at application startup. Start the application from the repository root:

```bash
uv sync --locked
uv run --locked alembic upgrade head
uv run uvicorn v_web.main:app --reload
```

To select another location, set `V_WEB_DATABASE_PATH` for both Alembic and the application:

```bash
export V_WEB_DATABASE_PATH=/absolute/path/to/v_web.sqlite3
uv run --locked alembic upgrade head
uv run uvicorn v_web.main:app --reload
```

The setting accepts a filesystem path, not a database URL. Relative paths use the startup working directory; `~` is expanded. Use an absolute path when launching from another directory. Empty or whitespace-only values are errors. No `.env` file is loaded automatically.

Startup creates missing parent directories, opens the database, and reports connection errors rather than falling back to another location. There is one engine and connection pool per application instance, disposed on shutdown. Importing the application does not open the database.

## Schema migrations

Run Alembic from the repository root. Online migrations reuse the application's SQLite engine settings, including foreign-key enforcement and explicit transactions. Revision `0001_client` creates the `client` table on an empty database, and `0002_authentication` adds the `identity`, `auth_session`, and `auth_token` tables. Alembic records applied revisions in `alembic_version`.

- `uv run --locked alembic current` shows the database's applied revision.
- `uv run --locked alembic upgrade head --sql` previews the upgrade SQL from an empty database without opening a database file.
- `uv run --locked alembic downgrade base` rolls back all revisions. **Rolling back `0002_authentication` drops the `identity`, `auth_session`, and `auth_token` tables with all their rows, including credentials and sessions; rolling back `0001_client` drops the `client` table and all its rows.** Use a disposable database for rollback practice.

For future schema changes, update the models, then run `uv run --locked alembic revision --autogenerate -m "Describe the change"` against an up-to-date database. Review both directions: autogeneration does not detect every change to `CHECK` constraints or SQLite table options. Use `uv run --locked alembic check` to check for differences Alembic can detect after upgrading.

## Keeping databases out of Git

Local databases may contain private client data and must never be committed. The root `.gitignore` excludes:

- the whole repository-root `data/` directory, which holds the default development database;
- files anywhere in the repository ending in `.db`, `.sqlite`, or `.sqlite3`;
- their SQLite sidecar files with `-journal`, `-wal`, or `-shm` suffixes.

Prefer the default location or a path outside the repository. When overriding `V_WEB_DATABASE_PATH` inside the repository, use one of the ignored extensions, and confirm the target before storing real data:

```bash
git check-ignore -v path/to/database.sqlite3
```

Ignore rules do not affect files already in the Git index. Check for tracked database files with:

```bash
git ls-files -- '*.db' '*.db-*' '*.sqlite' '*.sqlite-*' '*.sqlite3' '*.sqlite3-*'
```

Remove an accidentally tracked database from the index without deleting the local file by using `git rm --cached <path>`. If a non-private fixture database is ever needed in the repository, add a narrow, documented `!` exception instead of weakening these rules.

The application does not create or manage production backups. The current operator-declared backup retention target is 30 days (`V_WEB_BACKUP_RETENTION_DAYS=30`); this is documentation only and is not read or enforced by the application. Configure and test the selected backup provider and all storage locations independently, including expiry of replicas and sidecars. See the [backup expiry and restoration policy](client-cooperation-policy.md#backup-expiry-and-restoration) before storing real client data.

## Connections and transactions

Use `create_database_engine()` from `v_web.database` for application engines. Each new SQLite connection enables and verifies `PRAGMA foreign_keys = ON`; it is not a one-time database-file setting.

Connections use Python's explicit transaction control (`autocommit=False`). The connection initializer temporarily enables autocommit to set the foreign-key pragma outside a transaction, then restores transaction control. `check_same_thread=False` supports FastAPI's worker threads; it does not make sessions safe for concurrent sharing.

## Request-scoped sessions

Database-backed endpoints should accept `session: SessionDep`, importing `SessionDep` from `v_web.database`. FastAPI caches the underlying `get_session` dependency within each request, so dependent functions share that request's session. Different requests receive different sessions.

Only requests using this dependency create a session; the welcome endpoint does not need one. The session closes after the request, including on errors, and rolls back any uncommitted work. Services or endpoints must explicitly commit successful writes; the dependency never commits automatically. Do not store request sessions globally or pass them to background work.

These are SQLModel database sessions, not authentication/login sessions.

## Table models

Table models live in the `src/v_web/models/` package. Import models from `v_web.models`; importing the package registers every table on the shared `metadata` object used by Alembic.

- `v_web.models.base` sets a naming convention for indexes, unique, check, foreign-key, and primary-key constraints. Stable names are required for Alembic batch migrations on SQLite. Every model module must import `base` before declaring tables.
- `v_web.models.types.UTCDateTime` stores timezone-aware datetimes as naive UTC values and returns them with `tzinfo=UTC`. It rejects naive datetimes. Use `utc_now()` for server-assigned timestamps.
- Store enums with `v_web.models.types.string_enum_type()`, which builds an explicit `sqlalchemy.Enum(..., native_enum=False, create_constraint=True, values_callable=...)` column type so the database stores the lowercase enum values and enforces them with a `CHECK` constraint. SQLModel's default enum mapping stores member names instead.
- Table models skip Pydantic validation. Database constraints are a backstop; the [client schemas](client-schemas.md) and services must validate and normalize input first.

Do not call `metadata.create_all()` in application code; use Alembic to create or change the schema.

### Client table

`v_web.models.Client` implements the [client field contract](client-fields.md) as table `client`:

| Constraint | Rule |
| --- | --- |
| Primary key | `id INTEGER PRIMARY KEY AUTOINCREMENT`; IDs of deleted or erased clients are never reused. |
| `uq_client_email` | Canonical email is unique across all account and cooperation states. |
| `NOT NULL` | `name`, `email`, both statuses, `created_at`, and `updated_at`. |
| `ck_client_name_not_blank` | `name` must contain non-space characters. |
| `ck_client_email_canonical` | `email` must be non-empty, already trimmed, and lowercase. |
| `ck_client_phone_not_blank`, `ck_client_company_not_blank` | Optional text is either `NULL` or non-blank; `NULL` is the only representation of a missing value. |
| `ck_client_account_status` | `pending_activation`, `active`, or `blocked`; database default `pending_activation`. |
| `ck_client_cooperation_status` | `active` or `ended`; database default `active`. |
| `ck_client_cooperation_ended_at_matches_status` | `cooperation_ended_at` is `NULL` while cooperation is active and required when it has ended. |

SQLite's `lower()` and `trim()` handle only ASCII letters and spaces, so the email check is a partial backstop. The shared normalization function from the [email policy](client-email-policy.md) remains authoritative. Text length limits are enforced by the [client schemas](client-schemas.md#validation-rules), not by the table.

### Project, Order, and cooperation transition tables

The `project` table stores a non-blank title and description, a required `ongoing`/`completed` status, a required `public`/`hidden` visibility, and UTC creation/update times. The approved contract and hide/delete rules are in [order policy](order-policy.md#project-contract). A referenced Project cannot be deleted because `order.project_id` uses `ON DELETE RESTRICT`.

The `order` table stores a required Client reference, an optional Project reference, non-blank title and description, status (`new`, `in_progress`, `completed`, or `cancelled`), UTC creation/update times, and `closed_at`. `client_id` and `project_id` use `ON DELETE RESTRICT` so neither Client nor Project deletion silently cascades through Orders. A check constraint requires `closed_at` to be null for open statuses and set for closed statuses. Request validation, ownership checks, status transitions, and private history are implemented according to the [order lifecycle policy](order-policy.md).

The `cooperation_transition` table records the Client, owner identity, previous and new cooperation statuses, and UTC occurrence time. It is private lifecycle history and cascades with the Client only as part of explicit erasure.

The `erasure_request` table stores at most one pending request per Client and its UTC request time. It is created by an authenticated client with verified email evidence and is visible only to the owner. Successful approval deletes this request together with the Client; it is not a permanent per-client erasure audit.

The model assigns `created_at` and `updated_at` on creation; `updated_at` changes whenever SQLAlchemy emits an `UPDATE` for the row. Status transitions, session revocation, and lifecycle history are service responsibilities and are not enforced by the table alone. Credential, role, and identity fields are intentionally absent from `client`; they live in the separate `identity` table described below.

### Authentication tables

`v_web.models.Identity`, `AuthSession`, and `AuthToken` (tables `identity`, `auth_session`, and `auth_token`) store credentials, roles, login sessions, and single-use tokens. They are defined in the [authentication storage](auth-storage.md) contract, which also lists the rules that services must enforce beyond the database constraints. Like the `client` table, they use non-reused integer IDs, named constraints, and `UTCDateTime` columns, and are created only by Alembic.

Key database-level guarantees: a client identity maps to exactly one Client through a unique `client_id` that blocks deleting the Client while it exists; at most one `owner` identity can exist; password hashes must be Argon2id strings; session and token digests must be 64-character lowercase hex values; and deleting an identity removes its sessions and tokens. Because Alembic does not compare `CHECK` constraints, `test/test_auth_models.py` verifies that the migrated constraints match the models.

## Local development checks

```bash
uv run --locked pytest -q test/test_migrations.py
```

Each test runs in its own pytest `tmp_path` with `V_WEB_DATABASE_PATH` pointing to a file there, regardless of the path exported in the shell. Even if a test unsets the variable, the relative default stays inside the temporary directory.

Use the shared `engine` or `session` fixture for tests that need tables. These fixtures apply `alembic upgrade head` to a fresh SQLite file, so model and schema tests exercise the migrated schema and its constraints. Tests that only need application startup can use the isolated path without applying migrations. The migration test rolls back to `base`, reapplies `head`, verifies the recorded revisions and tables, and runs `alembic check` for model drift. Never run downgrade checks against a development database.
