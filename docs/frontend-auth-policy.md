# Frontend and authentication

Agreed on 2026-11-27. This document selects the first-version approach and records the requirements for the implemented Jinja2 pages, authentication, and session storage.

## Approved choices

| Area | Decision |
| --- | --- |
| Frontend | FastAPI serves HTML rendered with Jinja2, using ordinary forms, CSS, and minimal JavaScript. |
| Deployment shape | Pages and their API requests use the same origin. No separate frontend server, SPA framework, or Node.js build is required. |
| Credentials | Email and password, with Argon2id password hashing through a maintained library. |
| Sessions | Database-backed server-side sessions identified by an opaque random token in an HttpOnly cookie. No JWT access/refresh flow. |
| Absolute lifetime | At most 12 hours from successful login, even with continued activity. |
| Idle timeout | Expire after 30 minutes without qualifying authenticated activity. |
| Persistent login | No "Remember me" option in the first version. |
| Password reset | Successful reset revokes all existing sessions and requires a fresh login. Requesting a reset email alone does not revoke sessions. |

## Server-rendered pages

- Keep templates under `src/v_web/templates/` and local static assets under `src/v_web/static/`. Resolve these resources relative to the package, not the shell's working directory, and include them in the installed package.
- Use shared Jinja2 layouts, semantic HTML, ordinary forms, and CSS. Core registration, login, profile, and order operations must not require a JavaScript application framework.
- Enable HTML autoescaping. Never mark client names, order descriptions, or other untrusted content as safe HTML.
- Use the same authorization and business rules for HTML handlers and any same-origin JSON endpoints. Hidden buttons and role-specific navigation are not access control.
- After a successful form mutation, use a redirect to a read-only page, normally HTTP 303. Display validation failures without pretending the operation succeeded or echoing passwords.
- Use state-changing requests for login, logout, verification, invitation redemption, and domain mutations. GET requests may render confirmation forms but must not perform those account or business actions.
- Use `Cache-Control: no-store` for private or personalized pages and authentication responses. Return explicit authentication/permission errors for JSON requests rather than a successful HTML login page.
- The public portfolio and project assistant remain separate from private client and owner pages. The assistant may search only public Project titles and descriptions; linking an Order to a public Project does not make the Order contents public.
- The public assistant is a deterministic, transient project finder; see the [project assistant boundary](project-assistant.md).

## Credentials and authenticated identity

- Reuse the canonical email rules in the [email policy](client-email-policy.md) for login lookup. Preserve the agreed verification and invitation flows.
- Hash and verify passwords with a maintained Argon2id implementation, as implemented in `v_web.passwords` and described in [password hashing](password-hashing.md); do not write custom password cryptography, store plaintext passwords, or put credentials in client response schemas.
- Client-chosen passwords must be 15 to 128 characters long, without composition rules, as defined in the [client schemas](client-schemas.md#validation-rules). Self-registration collects the password; the account becomes active only after email verification.
- Use generic errors for incorrect email/password combinations. Rate-limit login and email-based authentication flows; confirm exact limits before implementing them.
- Client login requires `account_status = active` and current activation readiness under the [status policy](client-status-policy.md). Public registration and account claiming must never create owner privileges.
- Resolve identity, roles, account restrictions, and record ownership on the server. Do not trust cookie contents, form fields, or hidden controls to assign these.
- Apply role and ownership checks at the protected operation boundary. The owner may access owner-administrative routes; a client principal may access only a record whose `client_id` matches the principal, and a client may never perform owner actions.
- Credentials, roles, and the mapping of authenticated identities to Client are stored as defined in the [authentication storage](auth-storage.md) contract. It does not move, duplicate, or replace the approved [Client fields](client-fields.md).

## Server-side session contract

- Generate session tokens from at least 32 cryptographically random bytes. The authentication cookie carries only the opaque token, not a user profile, role, email, or serialized session payload.
- Store a digest of the authentication token and server-side metadata sufficient to identify its subject, issue time, last activity, absolute expiry, and revocation state. Use the application database, including SQLite during development, rather than process-local memory.
- A signed client-side session payload is not a substitute for this database-backed store. Never place authentication tokens in URLs, HTML/JSON response bodies, browser localStorage/sessionStorage, JavaScript-readable cookies, or logs.
- Issue a fresh token after successful login. Do not promote or reuse a caller-supplied or pre-authentication session identifier; replace the current browser's previous session to prevent session fixation.
- Every protected request must validate the stored session and the current account permissions. Missing, expired, revoked, or orphaned sessions cannot authenticate a request.
- Session-store failures must fail closed for protected operations and be reported as service failures, not silently treated as successful authentication or a reason to trust client data.
- Coordinate session issuance with password reset and account blocking so a concurrent login cannot create a valid session using stale credentials or access state.

## Cookie and CSRF requirements

- In production, use `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, and a host-only cookie with no `Domain` attribute. Serve authentication over HTTPS.
- Use a browser-session cookie, without a persistent "Remember me" expiry. Browser session restoration may preserve cookies, so browser closure is not a reliable logout or revocation mechanism.
- An insecure-cookie exception is permitted only for explicit local HTTP development. Never enable it automatically from untrusted request headers or silently fall back to it in production.
- Keep pages and browser APIs on the same origin; do not enable permissive credentialed CORS for the first version.
- Protect state-changing HTML and cookie-authenticated API requests with CSRF tokens bound to the relevant session. Cover login and other pre-authentication forms as well as authenticated forms; `SameSite` alone is insufficient.
- Use distinct CSRF tokens in hidden form fields or a validated header for JSON requests; never expose the authentication session token as a CSRF token. Rotate the relevant anti-CSRF state when authentication establishes a new session.
- Validate redirect destinations against the configured application origin. Do not redirect users or generate security links from arbitrary supplied URLs.

## Expiration and activity

- At login, initialize last activity to the login time and the absolute deadline to login time plus 12 hours.
- Reject a session when server UTC time is at or beyond either its absolute deadline or last qualifying activity plus 30 minutes. Neither a browser clock nor cookie expiry overrides these checks.
- Successful authenticated page loads and authorized user operations may refresh last activity. Static assets, health checks, and background keep-alive/poll-only routes do not count.
- Typing into an unsubmitted form does not refresh activity. An expired form submission must not change data or be automatically replayed after login; show that a new login is required.
- Activity never extends the absolute 12-hour deadline. Activity updates must not move the recorded time backward or recreate/revive an expired, revoked, or deleted session.
- Cleanup jobs may remove expired sessions, but authorization must reject them even before cleanup runs.

## Logout and revocation

| Event | Required effect |
| --- | --- |
| Logout | Revoke the current server-side session and clear its cookie. Other devices remain signed in until their own expiry or revocation. |
| Request a password-reset email | Do not change existing sessions or credentials. |
| Complete a password reset | Revoke all existing sessions for that identity as part of the credential change; require fresh login, with no automatic sign-in. |
| Complete a verified email change | Revoke all existing sessions for that identity in the same transaction as the address change; require fresh login, with no automatic sign-in. |
| Block an account | Only the owner may set the account to `blocked`. Revoke its sessions and deny subsequent protected requests. Guarded owner unblocking does not revive old sessions. |
| Erase a client/account | Revoke and remove the associated authentication material according to the retention policy; old cookies must not regain access. |
| End cooperation | Preserve otherwise valid sessions and profile/history access, but enforce the separate order restrictions. |
| Restore cooperation | Do not restore expired/revoked sessions or remove an independent account block. |

Apply the approved [cooperation lifecycle policy](client-cooperation-policy.md). The 12-hour session lifetime and 30-minute idle timeout do not alter the 24-hour invitation expiry or the 24-month client-retention period.

## Acceptance examples for implementation

| Scenario | Required outcome |
| --- | --- |
| Complete a core form flow without JavaScript | The server-rendered flow still works with server-side validation and CSRF protection. |
| Display client-supplied HTML in an order description | Render it as escaped content, not executable markup. |
| Authenticate with valid credentials and a pre-existing browser session | Issue a fresh session token and invalidate the replaced session. |
| Send a missing, modified, or revoked session token | Do not authenticate the request. |
| Reach exactly 30 minutes without qualifying activity | Require a new login; do not refresh the expired session. |
| Remain active until exactly 12 hours after login | Require a new login despite recent activity. |
| Submit a mutation with an expired session or missing/incorrect CSRF token | Reject without applying the mutation. |
| Logout and replay the old cookie | Reject subsequent authenticated use of that cookie. |
| Request recovery, then complete a password reset | Requesting alone preserves sessions; completion revokes them all and requires login. |
| Block an account or erase its identity | Previously valid cookies cannot authorize subsequent requests. |
| End cooperation with a valid session | Preserve permitted profile/history access, but reject new orders. |
| The session database is unavailable | Report failure for protected operations; do not fall back to trusting the cookie. |

## Implementation status

The server-rendered registration, invitation acceptance, email verification, login/logout, password-recovery, client profile/order, and owner client/order pages are implemented. Authentication uses database-backed opaque cookie sessions, and browser mutations use session-bound CSRF validation. Password recovery and verified email changes use expiring, single-use tokens and revoke sessions after successful credential/address changes. Login attempts and password-recovery requests are limited per client IP to 10 login attempts and 5 recovery requests per 15-minute sliding window.

The credential, role, session, and one-time-token tables are defined in the [authentication storage](auth-storage.md) contract and created by Alembic migrations. Client input validation, including password length, is defined in the [client schemas](client-schemas.md). Client status values and registration defaults are approved in the [status policy](client-status-policy.md); runtime behavior must preserve these and the approved field and lifecycle contracts.

## Using login and logout

Open `/login` after [creating the owner](owner-account.md), [verifying registration](registration.md), or [accepting an invitation](client-invitations.md). A successful POST redirects to `/account`, a private page with a sign-out form. Client accounts also have links to `/profile` for approved profile edits and `/orders` for private order history and submission. A new email address is changed only through the separate email-verification flow. Loading `/login` or the public home page does not keep a session alive. Submitting `/logout` revokes only the current session and redirects to `/login`. Authentication store failures return HTTP 503, not a successful login or logout.

The `v_web_session` cookie is secure by default. Use HTTPS, or for **local HTTP development only**, set `V_WEB_ALLOW_LOCAL_HTTP_COOKIE=1` with a loopback HTTP `V_WEB_BASE_URL` and bind the server to loopback. The default is `0`; request headers do not determine the cookie flags.

In `v_web.sessions`, `authenticate_activity` validates the cookie and resolves the server-side identity. Call it inside the same transaction as any protected operation; roll back the transaction on permission denial so the request does not count as activity. [Owner blocking](client-status-policy.md#managing-client-access) calls `revoke_all` in that transaction; the future completed-reset operation must do the same.
