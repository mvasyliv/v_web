# Tasks

Use `- [ ]` for open tasks and `- [x]` for completed tasks. Keep completed items here; record their outcomes in [WORK_LOG.md](WORK_LOG.md).

- [x] Set up the FastAPI project and its first endpoint.
- [x] Document the English-language policy and task workflow.
- [x] Plan the portfolio website and self-service client lifecycle.

## Confirmed scope

v_web will showcase completed and ongoing projects. Clients can register themselves, and the site owner can also register clients. The initial working flow covers registration, editing client information, placing orders, and ending cooperation. A visitor-support chatbot or agent is planned for a later stage.

Use FastAPI and SQLModel, with SQLite for development. Serve Jinja2 HTML pages and use database-backed cookie sessions according to the approved [frontend and authentication policy](docs/frontend-auth-policy.md). The production database has not been selected.

## Proposed first delivery

Build one small, complete flow before expanding the portfolio or adding the assistant. An order is a request for work, optionally linked to a portfolio Project, without budget, deadline, or online-payment features in the first version. Follow the approved [order policy](docs/order-policy.md).

The checklist below tracks the planned work. Resolve the product decisions first, then implement the dependent features. Complete each feature with its relevant tests.

### 1. Confirm the basic rules

- [x] Confirm required Client fields. See the approved [Client field contract](docs/client-fields.md).
- [x] Define email normalization and uniqueness rules, including how an owner-created client claims an account securely. See the approved [email policy](docs/client-email-policy.md).
- [x] Decide how ending cooperation affects login, new orders, open orders, reactivation, and retention of personal data. See the approved [cooperation lifecycle policy](docs/client-cooperation-policy.md).
- [x] Confirm the minimum order fields, allowed status transitions, and whether orders can request custom work unrelated to an existing portfolio project. See the approved [order policy](docs/order-policy.md).
- [x] Choose a minimal frontend and authentication approach before implementing login and pages; consider server-rendered pages and cookie-based sessions for the first version. See the approved [frontend and authentication policy](docs/frontend-auth-policy.md).
- [x] Confirm concrete account/cooperation status values and initial states for self-registration and owner-created clients. See the approved [Client status policy](docs/client-status-policy.md).

### 2. Add the database foundation

- [x] Add SQLModel and Alembic dependencies and update the uv lockfile.
- [x] Configure the SQLite database location, enable foreign-key enforcement, and provide one database session per request. See the [database setup](docs/database.md).
- [x] Ignore local SQLite database files and sidecar files in Git; document the development database location. See [keeping databases out of Git](docs/database.md#keeping-databases-out-of-git).
- [x] Define the Client table using the agreed fields and database-level constraints. See the [Client table](docs/database.md#client-table).
- [x] Define separate registration, client creation, partial update, and response schemas; exclude credential fields from client responses. See the [client schemas](docs/client-schemas.md).
- [x] Declare directly imported third-party packages (Pydantic, SQLAlchemy) as direct project dependencies instead of relying on transitive installs.
- [x] Organize client imports to satisfy Ruff I001.
- [x] Configure Alembic for SQLite and create the initial Client migration. See [schema migrations](docs/database.md#schema-migrations).
- [x] Set up an isolated test database and verify migrations without touching development data. See [local development checks](docs/database.md#local-development-checks).

_### 3. Add registration and access control

- [x] Define credential/role storage, identity-to-Client mapping, and authentication/session tables and migrations without silently changing the approved Client field contract. See the [authentication storage](docs/auth-storage.md) contract.
- [x] Add maintained Argon2id password-hashing support and a controlled way to create the site-owner account; public registration must never grant owner privileges. See [password hashing](docs/password-hashing.md) and the [owner account](docs/owner-account.md) command.
- [x] Implement self-registration with input validation, email ownership verification, and duplicate-email handling; never echo submitted passwords or raw validation input in error responses. See [self-registration](docs/registration.md).
- [x] Implement owner-created client records with a secure invitation or account-claim flow so clients choose their own passwords. See [client invitations](docs/client-invitations.md). Done as a service layer, operator commands (`v-web create-client`, `v-web resend-invitation`), and public acceptance pages; owner HTTP pages wait for owner login.
- [x] Enforce the approved defaults for both creation paths and guarded activation after email verification and client password setup. See the [shared activation guard](docs/client-status-policy.md#implementation-notes).
- [x] Implement login/logout with database-backed opaque sessions, secure cookies, token rotation, a 12-hour absolute limit, a 30-minute idle timeout, and revocation enforcement. See [using login and logout](docs/frontend-auth-policy.md#using-login-and-logout).
- [x] Implement owner-only account blocking/unblocking, recomputing readiness on unblock and preserving cooperation state while revoking access as required. See [managing client access](docs/client-status-policy.md#managing-client-access).
- [x] Add session-bound CSRF protection to state-changing forms and cookie-authenticated APIs, including pre-authentication forms; keep GET requests free of account/business mutations.
- [x] Implement password recovery with expiring, single-use tokens and rate limits for authentication and email-sending endpoints; successful reset must revoke all sessions and require a fresh login._
- [x] Define how a verified email change affects sessions before implementing email edits.
- [x] Restrict administrative actions to the owner and client actions to the authenticated client's own records.
- [x] Test cookie flags, login rotation, expiration boundaries, revocation, CSRF rejection, and authentication-store failures with an isolated database.
- [x] Test status enums/defaults, activation guards, blocking/unblocking, concurrent activation/blocking, and all independent account/cooperation combinations._

### 4. Complete the client lifecycle

- [x] Add owner access to client details and a paginated client list with cooperation-status filtering; add a client's own-profile endpoint.
- [x] Allow clients to edit approved profile fields and owners to edit authorized client fields; protect roles and statuses, and re-verify changed email addresses.
- [x] Remove duplicate imports and organize profile-route imports to satisfy Ruff.
- [x] Initialize email-change input locals before JSON/form parsing so static analysis can verify definite assignment.
- [x] Narrow the optional client ID before client-profile database lookups and email-change service calls.
- [x] Guard optional database-generated IDs in local variables before constructing verified email-change state.
- [x] Use SQLModel's `Session.exec()` for email-change queries.
- [x] Fix an optional integer passed where an integer is required.
- [x] Remove redundant parentheses.
- [x] Resolve a possibly unassigned local variable named `update`.
- [x] Avoid dereferencing the template environment while it is typed as optional.
- [x] Organize Python imports flagged by Ruff.
- [x] Declare Starlette as a direct dependency for the imported static-files module.
- [x] Narrow optional form email values before passing them to string parameters.
- [x] Remove unused intermediate project ID.
- [x] Avoid using validated order data in an error path that may not have assigned it.
- [x] Give verified email changes a dedicated token purpose, migration, and end-to-end CSRF-protected confirmation.
- [x] Implement owner-only ending cooperation; reject clients with `new` or `in_progress` Orders, record the UTC end time and private transition, and preserve Client and Order records.
- [x] Implement owner-only reactivation and private lifecycle event history, preserving the retained Client and handling repeated requests safely.
- [ ] Define applicable legal retention exceptions, erasure-request verification, and backup expiry/restoration procedures before collecting real client data. (Baseline safeguards and the operator-declared 30-day target are documented in `docs/client-cooperation-policy.md`; jurisdictions supplied are Ukraine and the United States. Still blocked on qualified jurisdiction-specific legal review, selecting the actual backup provider/storage locations, configuring and verifying their 30-day expiry, and testing erasure replay and restoration.)
- [x] Implement default-off 24-month retention cleanup and verified in-account early-erasure requests; transactionally remove client-linked live records. (Runtime implementation is gated by `V_WEB_ERASURE_ENABLED`; legal exceptions and external backup deletion are not implemented. Do not enable until the preceding legal-retention and backup/restore task is complete.)
- [x] Test both registration paths, profile updates, cooperation termination/reactivation, repeated and concurrent operations, retention deadlines and erasure, invalid input, duplicate emails, missing records, and unauthorized access.
- [x] Audit lifecycle checklist status against the implementation and tests; distinguish implemented-but-gated erasure from the outstanding legal and backup prerequisites.

### 5. Add the first order flow

- [x] Define the Project fields, visibility/deletion rules, and completed/ongoing states; create its table and Alembic migration before the Order project foreign key.
- [x] Create the Order table and Alembic migration after the Client and Project tables, with required Client and optional Project references, statuses, and closure constraints.
- [x] Define Order request/response schemas and input validation according to the approved order policy.
- [x] Allow an authenticated client to submit an order and view only their own orders; assign ownership on the server.
- [x] Allow clients to cancel only their own new orders through an authorized cancellation action.
- [x] Allow the owner to review orders, apply approved status transitions, and explicitly reopen closed orders during ongoing cooperation; record private status history.
- [x] Test order ownership, project references, validation, transition permissions, closure timestamps, concurrent actions, and the effect of ending cooperation on new and existing orders.

### 6. Connect the website pages

- [x] Add Jinja2 and form-handling dependencies; set up shared templates and local static assets inside the application package, with package-relative resource paths. `jinja2`, `python-multipart`, and shared `base.html` templates are in place; package-local CSS is served from `/static/`.
- [x] Add registration, invitation acceptance, email verification, login, logout, and password-recovery pages.
- [x] Add private client pages for editing a profile, submitting an order, cancelling a new order, and viewing order history. Client-only `/profile`, `/orders`, and `/orders/new` pages use the existing profile and order authorization, validation, lifecycle, and CSRF rules.
- [x] Add private owner pages for registering clients, editing client information, blocking/unblocking accounts, ending/restoring cooperation, and managing orders. Owner-only client management and order review pages reuse the approved invitation, profile, access, cooperation, and order-transition services.
- [x] Verify the complete client and owner flows through the website, including denied access to another client's data.
- [x] Document local startup, migrations, owner-account setup, HTTPS/cookie/CSRF configuration, and the agreed client and order lifecycle.

### Later milestones

- [x] Add public project listing and detail pages.
- [x] Add owner-only tools for creating and editing portfolio projects.
- [x] Add a visitor-support assistant grounded in public project information, without access to private client records or orders.
