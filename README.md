# v_web

`v_web` is a FastAPI website with server-rendered Jinja2 pages. The public portfolio is available at `/projects`, with a deterministic project assistant at `/assistant`; private workflows cover client onboarding and account management, client profiles and orders, and owner management of projects, clients, and orders.

## Local development

Install the locked dependencies, apply database migrations, and start the application from the repository root:

```bash
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked uvicorn v_web.main:app --reload
```

Open <http://localhost:8000/projects> to browse the public portfolio. The root `/` endpoint remains a JSON welcome response. The default SQLite database is `data/v_web.sqlite3`, relative to the application startup directory. The default development email backend writes messages to `data/outbox/`; it does not deliver email. Open the `.eml` message there to follow a registration or invitation link.

To use a different SQLite file, set the same path for migrations and the application:

```bash
export V_WEB_DATABASE_PATH=/absolute/path/to/v_web.sqlite3
uv run --locked alembic upgrade head
uv run --locked uvicorn v_web.main:app --reload
```

The application does not create tables or run migrations at startup. Keep local databases and outbox messages private and out of Git; see [database setup](docs/database.md) for path, migration, backup, and transaction details. Production backup retention is not enforced by the application; the documented operator target is 30 days and still requires provider-specific configuration and testing.

For local HTTP only, enable the explicitly insecure development cookie while the trusted base URL remains loopback:

```bash
export V_WEB_ALLOW_LOCAL_HTTP_COOKIE=1
```

The default is `0`. Do not use this exception outside local development.

## Create the site owner

After migrating the database, create the single owner account from the operator's terminal:

```bash
uv run --locked v-web create-owner --email owner@example.com
```

The command prompts for the password twice without displaying it. For automation, use `--password-stdin` and a protected input source; never put the password in a command-line argument or environment variable. Owner creation is an operator-only action, not a website registration flow. See [owner account setup](docs/owner-account.md).

## HTTPS, cookies, and CSRF

Use HTTPS for any non-local deployment. Set `V_WEB_BASE_URL` to the trusted public HTTPS origin (for example, `https://example.com`) so email links use that origin; links are not built from request headers. Configure email delivery with `V_WEB_EMAIL_BACKEND=smtp`, `V_WEB_EMAIL_FROM`, and the required `V_WEB_SMTP_*` settings. Keep SMTP credentials in the deployment's secret store.

Authentication cookies are `HttpOnly`, `Secure`, `SameSite=Lax`, host-only, and scoped to `/` by default. Terminate TLS at the application or at a correctly configured trusted reverse proxy; do not enable the local HTTP cookie exception in production. All state-changing browser forms, including login and logout, require CSRF validation bound to the current authenticated session or anonymous pre-login state. Keep pages and browser requests on the same origin; there is no separate frontend or permissive credentialed CORS setup. See [frontend and authentication policy](docs/frontend-auth-policy.md) and [registration configuration](docs/registration.md#configuration).

## Client and order lifecycle

- Clients can self-register or be created by the owner. Both paths begin with `pending_activation` account status and active cooperation. Self-registration requires email verification; owner-created clients claim their account and choose a password through a single-use invitation. Neither path lets the owner choose a client's password.
- A client account becomes `active` after email verification and client-established password setup. The owner can block or unblock account access independently of cooperation. A blocked client cannot sign in; unblocking does not restore revoked sessions.
- An active client can edit allowed profile fields and request an email change, which takes effect only after verification. A client can access only their own profile and order history. Ending cooperation does not itself disable account access.
- Clients can submit a new order only while cooperation is active, with a required title and description and an optional reference to a public project. Orders and their details remain private to the client and owner; a public project reference does not make an order public.
- Clients may cancel only their own `new` orders. The owner may start `new` work, complete or cancel `in_progress` work, and explicitly reopen a closed order as `in_progress` while cooperation is active. Each real status change is recorded in private history.
- The owner may end cooperation only when the client has no `new` or `in_progress` orders. Ending preserves the client and order history, prevents new orders, and leaves otherwise eligible profile and history access available. The owner can restore cooperation on the retained client; restoration does not remove an independent account block.
- The owner creates and edits portfolio projects at `/owner/projects/manage`. Both status (`ongoing` or `completed`) and visibility (`public` or `hidden`) must be explicitly selected. Hidden projects are not publicly accessible; hiding one does not alter linked orders.
- Visitors can ask the [project assistant](docs/project-assistant.md) to find relevant public projects. It searches only project titles and descriptions marked public; it does not use a language-model provider, save questions, or access client or order records.

The separate account/cooperation states, retention rules, and approved transitions are detailed in the [client status policy](docs/client-status-policy.md), [cooperation lifecycle policy](docs/client-cooperation-policy.md), and [order lifecycle policy](docs/order-policy.md). Legal-retention and backup/restore prerequisites remain unresolved; do not use real client data until those deployment requirements are reviewed and satisfied.
