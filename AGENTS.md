# Working on v_web

These rules apply to every agent working anywhere in this repository.

- Use English for all project content you write, including code identifiers, comments, docstrings, documentation, task descriptions, and work log entries.
- Before starting work, read [TASKS.md](TASKS.md). If the task is not listed, add it as an unchecked item (`- [ ]`) with a short description of the intended result.
- When the result is complete and verified, mark the task as done (`- [x]`) and append a dated entry to [WORK_LOG.md](WORK_LOG.md) in the same change. Use the same task title and describe what actually changed.
- Leave unfinished or blocked tasks unchecked. Note any blocker next to the task so another contributor can pick it up.

## Project direction

- Build a website showcasing the owner's completed and ongoing projects.
- Use FastAPI and SQLModel, with SQLite for development. Consult [TASKS.md](TASKS.md) for implementation status before treating planned features as available.
- Follow the [database setup](docs/database.md) for development paths, connection initialization, and request-scoped SQLModel sessions.
- Start with client records and the complete client lifecycle: registration, profile updates, and ending cooperation. Support both self-registration and registration by the site owner.
- Follow the approved [Client field contract](docs/client-fields.md). Keep the explicitly pending lifecycle and authentication decisions open until confirmed.
- Declare every third-party package imported by project code as a direct dependency with `uv add`; do not rely on packages installed only transitively.
- Use the [Client request and response schemas](docs/client-schemas.md) and the shared `normalize_email()` for client input; never return credentials or raw validation input.
- Follow the approved [Client status policy](docs/client-status-policy.md) for separate account/cooperation enums, registration defaults, activation, and blocking/unblocking.
- Follow the approved [authentication storage](docs/auth-storage.md) contract for credentials, the single owner, identity-to-Client mapping, login sessions, and one-time tokens; never add credential or role fields to Client.
- Hash and verify every password only through `v_web.passwords`, following the approved [password hashing](docs/password-hashing.md) rules. Create the site owner only through the operator command in [owner account](docs/owner-account.md); never add an HTTP path that creates or assigns an owner.
- Follow the approved [Client email and account-claim policy](docs/client-email-policy.md) for normalization, uniqueness, and invitations.
- Follow [client invitations](docs/client-invitations.md) for owner-created clients: they are created only through `v_web.invitation` or the operator commands, never with a password chosen by the owner; invitation tokens are single-use, expire after 24 hours, and are never logged or printed.
- Follow [self-registration](docs/registration.md) for the registration and email-verification flow, settings, token handling, and neutral responses; never echo passwords or raw input, and never log tokens or verification links.
- Follow the approved [Client cooperation lifecycle policy](docs/client-cooperation-policy.md) for access after ending cooperation, order restrictions, reactivation, and personal-data retention.
- Follow the approved [Order field and lifecycle contract](docs/order-policy.md) for request fields, optional project references, status transitions, and actor permissions.
- Follow the approved [frontend and authentication policy](docs/frontend-auth-policy.md): Jinja2 server-rendered pages, Argon2id passwords, database-backed opaque cookie sessions, and CSRF protection.
- Allow registered clients to place orders and access their own information. Provide separate, authorized owner access for managing clients and orders.
- Add a visitor-support chatbot or agent in a later milestone.

## Planning and data boundaries

- Treat the milestone details in [TASKS.md](TASKS.md) as proposals until their product decisions are confirmed. Do not silently decide unresolved account, order, or cooperation policies during implementation.
- Keep authentication access separate from cooperation status. Ending cooperation, disabling login, and deleting personal data are different operations.
- Keep client profiles and orders private to the relevant client and authorized site owner. Never publish credentials in documentation or logs.
- The future public assistant should use public project information, not private client or order data.
