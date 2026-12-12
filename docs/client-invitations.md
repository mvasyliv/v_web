# Client invitations

Implements the owner-created branch of the approved [email and account-claim policy](client-email-policy.md#claiming-an-owner-created-client). The service lives in `v_web.invitation`, the pages in `v_web.web.invitation`, and the operator commands in `v_web.cli`. Self-registration is described separately in [self-registration](registration.md).

## Who creates clients

The site owner can create clients through the authenticated owner page at `/owner/clients/manage/new` or by using the operator command on the server, like the owner account itself ([owner account](owner-account.md)). The HTTP route authenticates the owner and calls `create_client_by_owner`; it does not accept a password. The `create_client_by_owner` and `reissue_invitation` service functions perform no authorization check: callers must already have established that the actor is the owner or an operator.

```
uv run --locked v-web create-client --name "Alice" --email alice@example.com [--phone "+380 44 123 45 67"] [--company "Acme"]
uv run --locked v-web resend-invitation --email alice@example.com
```

- The commands read the same `V_WEB_DATABASE_PATH` as the application and refuse a missing or unmigrated database.
- Neither command accepts a password: the client chooses it through the link.
- Input is validated with the `ClientCreate` schema. Invalid input is reported by field name only; submitted values are never echoed.
- The email settings (`V_WEB_BASE_URL`, `V_WEB_EMAIL_BACKEND`, and the SMTP variables from [self-registration](registration.md#configuration)) are checked before anything is written. The invitation link is always built from `V_WEB_BASE_URL`.
- The command prints the email backend that was used. It never prints the token or link. With the development `file` backend, the message is a file in `V_WEB_OUTBOX_DIR`.
- If delivery fails, the record is kept and the command exits with an error naming the exception class only, then points to `resend-invitation`. Unlike the public flow, an operator needs to see delivery failures.

## Creation

`create_client_by_owner(session, ClientCreate)` runs one transaction:

| Situation | Outcome |
| --- | --- |
| New canonical email | Create the Client (`pending_activation`, cooperation `active`), a client identity with no `password_hash` and no `email_verified_at`, and one `invitation` token. Returns an `InvitationRequest` that must be emailed. |
| Email of any existing Client, in any state, or of the owner | `ClientEmailInUseError`; nothing is stored. The operator is told, because the conflict is not private to them. |
| Lost race for the same email (`client.email` unique violation) | `ClientEmailInUseError`. Other integrity errors are re-raised. |

The identity gets neither a role other than `client` nor any credential, and creating the record verifies nothing.

## Reissuing

`reissue_invitation(session, email)` normalizes the email and looks up the Client with its identity:

| Situation | Outcome |
| --- | --- |
| Unclaimed identity: role `client`, no `password_hash`, no `email_verified_at` | Revoke every unconsumed, unrevoked earlier invitation and issue a new one in the same transaction. The partial unique index `uq_auth_token_active_invitation` requires the revocation first. |
| No Client, or a Client without an identity | `ClientNotFoundError`. |
| Identity with a password or a verified email | `AlreadyClaimedError`: such accounts use password recovery. Nothing is reset. |

Reissuing does not change the profile, the account status (including a block), or cooperation.

## Tokens

- 32 random bytes from `v_web.tokens.generate_token` (43 URL-safe characters); only the SHA-256 digest is stored.
- Lifetime: 24 hours, valid until strictly before `expires_at`.
- Bound to the identity and the canonical email at issue time. It stops working if the Client's email changes.
- Only the latest invitation can be redeemed.
- Raw tokens and links are never logged. The delivery failure log names only the exception class. The uvicorn access-log filter already redacts `?token=` values.

## Email

`build_invitation_message` produces a plain-text message with the link `{V_WEB_BASE_URL}/invitation/accept?token=...`. It states the 24-hour, single-use lifetime, that only the most recent invitation works, and that the message can be ignored. It says only that an account is waiting to be set up, nothing about its state.

## Pages

| Step | Route | Behavior |
| --- | --- | --- |
| 1 | `GET /invitation/accept?token=...` | Shows the password form. It never reads the database or consumes the token, so link-following mail scanners cannot use the invitation up. A missing or malformed token shows the generic invalid page (400). |
| 2 | `POST /invitation/accept` | Form fields `token`, `password`, and `password_confirmation`. Success redirects with 303 to `/invitation/complete`. |
| 3 | `GET /invitation/complete` | Static confirmation. The client can now sign in at `/login`. |

Rules for the pages:

- A mismatched confirmation or a password outside 15 to 128 characters re-renders the form (422) with a fixed message. The token is not consumed, so the recipient can retry. The password is never echoed.
- An unknown, malformed, expired, used, or superseded token, an account that is no longer unclaimed, and a changed email all show the same generic page (400) without saying which check failed.
- Responses use the private-page headers (`Cache-Control: no-store`, `Referrer-Policy: no-referrer`, no scripts, no third-party content), so the token does not leak through referrers or caches.

The owner may create and view client records through the private `/owner/clients/manage` pages. Creation follows the same service and invitation rules as the operator command; an unclaimed account can receive a fresh invitation from its management page. Client profile edits, account access, cooperation, and verified email changes use their separately authorized routes and policies.

## Redemption

`accept_invitation(session, token, password)`:

1. Reject a malformed token. Look up the token, its identity, and its Client; refuse unless it is unconsumed, unrevoked, unexpired, the identity is still unclaimed, and `Client.email` equals the bound email.
2. End the read transaction, then hash the password with `v_web.passwords.hash_password`, so no database lock is held while Argon2 runs. An invalid password raises `InvalidPasswordError` and consumes nothing. Unknown tokens skip hashing.
3. In one transaction with guarded updates and row-count checks:
   - consume the token only where it is still unconsumed, unrevoked, and unexpired;
   - set `password_hash` and `email_verified_at` only on the same client identity, still linked to the same Client, where both are still `NULL`;
   - apply the [shared activation guard](client-status-policy.md#implementation-notes) against the current Client email, account status, and identity readiness.
4. Commit. Any failed guard rolls everything back and raises `InvalidInvitationError`.

Two concurrent redemptions therefore succeed at most once, and a concurrent reissue, claim, or email change is never overwritten. The Client keeps its ID, profile, and order references. Redemption never changes cooperation status, never grants owner privileges, and never removes an owner-imposed block (a blocked account stays blocked, but the password and verification are recorded). This also serves ended cooperation: the account can be claimed, and access afterwards follows the [cooperation policy](client-cooperation-policy.md).

## Public registration of an unclaimed address

An unclaimed owner-created record is served by the invitation flow, as the policy requires. When a visitor self-registers with its canonical email, `register_client` discards the submitted profile and password, issues a fresh invitation for the existing record (revoking earlier ones), and sends it to the record's own address. The response is the same neutral acknowledgment as for every other case, so the visitor learns nothing. The requester can never overwrite the profile or choose the credentials; only the mailbox owner can claim the account. A blocked client or one with ended cooperation receives nothing, as before.

## Known gaps

These belong to later tasks in [TASKS.md](../TASKS.md); none is implemented yet.

- **Rate limits** on invitation issuance, resends, public registration of unclaimed addresses, and redemption attempts. Until then, repeated public registrations can mail an invitation to a record's address.
- **Concurrent creation across tables.** The owner-versus-client email check is made before the insert because the database cannot enforce uniqueness across two tables; a simultaneous creation of the same address as owner and client is not prevented.
- **Password recovery** for claimed accounts.
