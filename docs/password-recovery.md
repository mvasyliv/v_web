# Password recovery

Implemented with the approved authentication/session, password-hashing, and CSRF contracts.

## Flow

| Step | Route | Behavior |
|---|---|---|
| 1 | `GET /password-recovery` | Render the email form. |
| 2 | `POST /password-recovery` | Look for a recoverable owner or verified client identity. Always redirect to the neutral check-email page. |
| 3 | `GET /password-recovery/check-email` | Show no account existence or delivery claim. |
| 4 | `GET /password-recovery/reset?token=...` | Render the password form without consuming the token. |
| 5 | `POST /password-recovery/reset` | Validate matching password input, consume the token, replace the password, bump `session_version`, and revoke all sessions. |
| 6 | `GET /password-recovery/complete` | Confirm the reset; no automatic login is performed. |

## Service rules

- Password-reset tokens use 32 random bytes and store only their SHA-256 digest.
- Tokens expire after 24 hours and are single-use.
- Reissuing a reset revokes earlier unconsumed reset tokens for the identity.
- Recovery is available to the owner and to clients with a password and verified email.
- The client email and token email must still match on redemption.
- Resetting never changes Client account/cooperation status or reactivates cooperation.
- A blocked client remains blocked; a pending client remains pending.
- Completing reset increments `identity.session_version` and revokes every login session for the identity in the same transaction.
- Requesting reset does not revoke sessions or change credentials.

## Response and rate-limit rules

- Recovery responses are neutral and never disclose whether an identity exists.
- Passwords and raw validation input are never echoed or logged.
- Invalid, expired, revoked, or reused reset links show one generic 400 page.
- Login and recovery POST endpoints are CSRF-protected.
- Per-IP sliding windows allow 10 login attempts and 5 recovery requests per 15 minutes. Rejected limits return HTTP 429.
