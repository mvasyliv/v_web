# Self-registration and email verification

Implemented on 2026-11-28 under the approved [email policy](client-email-policy.md), [status policy](client-status-policy.md), [authentication storage](auth-storage.md), and [frontend and authentication policy](frontend-auth-policy.md). This document records the flow, the configuration, and the decisions taken while implementing it.

## Flow

| Step | Route | Behavior |
| --- | --- | --- |
| 1 | `GET /register` | Server-rendered form: name, optional company, email, password. |
| 2 | `POST /register` | Validates the whole form with `ClientRegistration`, calls `register_client`, and always answers `303` to `/register/check-email` for well-formed input. |
| 3 | `GET /register/check-email` | Neutral page: "if the address can be registered, a message will be sent". It never claims that an account exists or that mail was delivered. |
| 4 | `GET /register/verify?token=...` | Shows a confirmation form. Opening the link never consumes the token or changes data, so mail scanners cannot redeem it. A malformed token renders a generic error page with `400`. |
| 5 | `POST /register/verify` | The visitor re-enters the registration password. On success the token is consumed, the email is marked verified, and a pending account becomes `active`; a blocked account stays blocked. The response is `303` to `/register/verified`. Every verification failure is one generic `400` page. |
| 6 | `GET /register/verified` | Read-only confirmation. It does not say whether the account became `active`, so a block is not revealed. |

Verification does not sign the visitor in. After activation, sign in at `/login`.

## Service rules (`v_web.registration`)

`register_client` hashes the password first (see [password hashing](password-hashing.md)), then runs one transaction:

| Situation for the submitted canonical email | Outcome |
| --- | --- |
| New address | Create the Client (`pending_activation`, cooperation `active`, self-registered), its client identity with the password hash, and one `email_verification` token. A verification email is sent. |
| Address used by the owner | Nothing is created or sent; the response is still the neutral acknowledgment. |
| Existing self-registered client that is still unverified, `pending_activation`, with active cooperation and a password hash | Revoke the earlier verification tokens and issue a new one. The name, company, and password hash are **not** changed. A new email is sent. |
| Verified, active, blocked, or ended client; an owner-created client without an identity; an unclaimed owner-created client that is blocked, ended, or not `pending_activation` | Nothing changes and nothing is sent. |
| Owner-created client whose identity is unclaimed (no password, no verified email), `pending_activation`, with active cooperation | The submitted profile and password are discarded. The earlier invitations are revoked and a new invitation is sent to the record's address; see [client invitations](client-invitations.md#public-registration-of-an-unclaimed-address). |
| Lost race for a new address (`client.email` unique violation) | Treated like an existing address. Other integrity errors are re-raised. |

`verify_registration` checks the token shape, loads the token, identity, and client, ends its read transaction so no database lock is held while hashing, and verifies the password (against a placeholder hash when the token is unknown, for uniform timing). It then runs guarded updates in one transaction:

1. Consume the token only while it is unconsumed, unrevoked, and before `expires_at` (checking the row count).
2. Set `email_verified_at` only for the same unverified client identity, still linked to the same Client, whose `password_hash` is still the value that was verified.
3. Apply the [shared activation guard](client-status-policy.md#implementation-notes) against the current Client email, account status, and identity readiness.

Any failure rolls back everything and raises one generic `InvalidVerificationError`. A blocked client gets `email_verified_at` but stays `blocked`; cooperation is never changed.

## Tokens

- 32 random bytes from `secrets.token_urlsafe`, which is 43 URL-safe characters. Only the SHA-256 digest is stored.
- Lifetime: 24 hours, valid until strictly before `expires_at`, matching the invitation policy.
- Only the latest token can be redeemed: reissuing revokes earlier unconsumed tokens. The database partial unique index covers invitations only, so this rule is enforced by the service.
- Single use, bound to the identity and canonical email at issue time.

## Pre-hijacking protection

Anyone can register an address they do not own. Without a second factor, an attacker who registered `victim@example.com` with their own password would keep that password after the victim clicks the link. Confirming requires the registration password, so the link alone proves nothing for the attacker's password and the attacker cannot confirm without the mailbox. Repeating a registration never replaces the stored hash.

Known consequence: if someone pre-registers a victim's address, the victim cannot take it over until password recovery exists.

## Error and response rules

- Passwords and raw input are never echoed. A rejected form is not repopulated.
- `422` validation responses use fixed, per-field messages written by the application. Pydantic messages, input values, and unknown field names are never returned. Unknown, repeated, or file fields produce one generic form error.
- A global handler returns only `loc` and `type` for validation errors raised by any other route, with no input and no message.
- Responses for new, repeated, owner, and blocked addresses are identical (`303` to the same page).
- Every response from these routes carries `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`. The pages use no scripts, styles, or third-party content.
- The database engine is created with `hide_parameters=True`, so failed statements never log password hashes or token digests.
- Uvicorn access logs redact `token=` values (`v_web.logging_filters`). Any reverse proxy in front must redact them too.
- Delivery failures (`OSError`, which includes `smtplib.SMTPException`, and `ValueError` for messages that cannot be encoded) are logged as the exception class name only, never addresses or links, and do not change the response. Any other exception is a programming error and propagates instead of being swallowed.

## Configuration

Settings are read once at startup from the environment (`v_web.settings.load_settings`). Unsafe combinations stop startup with a `SettingsError` that never contains secret values.

| Variable | Default | Rule |
| --- | --- | --- |
| `V_WEB_BASE_URL` | `http://localhost:8000` | Trusted origin used to build links; never taken from request headers. A bare `http(s)` origin with no userinfo, path, query, or fragment. Plain `http` only for loopback hosts. |
| `V_WEB_EMAIL_BACKEND` | `file` | `file` writes `.eml` files and delivers nothing; allowed only with a loopback base URL. `smtp` delivers through SMTP. |
| `V_WEB_EMAIL_FROM` | `no-reply@localhost` | Required explicitly for `smtp`. A plain address with no `<>` or line breaks. |
| `V_WEB_OUTBOX_DIR` | `data/outbox` | Where the file backend writes (`0600` files; `/data/` is git-ignored). |
| `V_WEB_SMTP_HOST` | none | Required for `smtp`. |
| `V_WEB_SMTP_PORT` | `587` | 1 to 65535. |
| `V_WEB_SMTP_USERNAME`, `V_WEB_SMTP_PASSWORD` | none | Set together or not at all; the password never appears in `repr`. |
| `V_WEB_SMTP_SECURITY` | `starttls` | `starttls`, `ssl`, or `none`; `none` only for a loopback SMTP host. |

The SMTP sender uses the standard library with a 10-second timeout. Tests inject an in-memory sender through `create_app(settings=..., email_sender=...)`.

## Decisions to keep in mind

- Confirmed with the owner: stdlib SMTP plus a file-based development backend, and re-entering the registration password on the verification page.
- Implementation choices that follow existing policy and are not separately approved: the 24-hour lifetime, latest-token-only redemption, fixed error wording, and not repopulating rejected forms.
- Verification does not require active cooperation (see the [cooperation policy](client-cooperation-policy.md)); it never changes cooperation.

## Known gaps

These belong to later tasks in [TASKS.md](../TASKS.md); none is implemented yet.

- **Rate limits** for registration, resends, and verification attempts. Until then, repeated registrations can send mail to a victim's address, and a holder of a token can guess the registration password online.
- **Email-change and profile-editing endpoints** remain pending; verified email changes revoke all sessions as defined by the approved policies.
- **Invitation/claim flow:** implemented in [client invitations](client-invitations.md). Password recovery is implemented; verified email changes remain missing.
- **Status transition history.** The private event table does not exist yet, so activation writes no event.
- **Request body size limits** are an infrastructure concern.
