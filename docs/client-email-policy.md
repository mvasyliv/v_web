# Client email and account claiming

Agreed on 2026-11-27. This document defines behavior for the planned client-management features; it does not implement registration or authentication. The `NOT NULL`, `UNIQUE`, and canonical-form constraints on `Client.email` are described in the [database documentation](database.md#client-table).

## Email normalization

Use one shared server-side normalization function for registration, owner-created clients, login lookup, invitations, recovery, and email changes.

1. Remove leading and trailing whitespace.
2. Validate a single email address using a maintained email-validation library. Reject empty or invalid addresses; do not repair internal whitespace, accept display-name strings, or implement a custom email parser.
3. Use the validator's normalized address and lowercase the entire address, including the part before `@`. Use a consistent domain representation so equivalent internationalized domain spellings compare equally.
4. Store the resulting canonical value in `Client.email`. Normalize all lookup and update inputs through the same function.

Case-insensitive matching of the entire address is an application policy, not a claim that every mail provider treats local-part case identically.

Preserve dots and `+tag` suffixes. Do not apply provider-specific alias rules or treat different domains as the same mailbox. One person may therefore control several distinct addresses under this policy.

Normalization must be idempotent. Do not rely on SQLite's `NOCASE` collation or on callers to supply an already-normalized value.

## Uniqueness

- One canonical email belongs to one Client for as long as that Client record exists.
- Enforce this with a database-level `NOT NULL` and `UNIQUE` constraint on canonical `Client.email`, not just an application lookup.
- Apply the rule to both registration paths and every account or cooperation state, including unclaimed accounts and ended cooperation.
- A state change does not release an email for a new Client. Erasure and personal-data retention follow the approved [cooperation lifecycle policy](client-cooperation-policy.md).
- Handle concurrent creation or email-change conflicts explicitly. Roll back the failed operation without merging records, transferring orders, or replacing another client's data.

The uniqueness rule identifies records by address, not by person, and does not imply that controlling an address proves a real-world identity.

## Claiming an owner-created client

1. The authorized owner creates a Client using the agreed profile fields and canonical email. The owner does not choose a client password, and creating the record does not verify email ownership.
2. Send an invitation only to that record's email address. The invitation contains a cryptographically random, single-use token and expires 24 hours after issuance.
3. The recipient opens a password-setup page. Opening the link alone must not consume the token, modify credentials, or enable login; email scanners can follow links automatically.
4. On explicit submission, validate the token again and let the recipient choose their own password. Successful redemption proves control of the invited mailbox.
5. Atomically store the securely hashed password, record email verification, and consume the invitation. Keep the same Client ID, profile, and order references.
6. Claiming an account must not change cooperation status, grant owner privileges, reset an already-claimed account, or override an explicit account access restriction.

Both registration paths begin in `pending_activation`. A successful onboarding flow may transition the account to `active` only after current-email verification and password setup, with no owner-imposed block. Apply the approved [status defaults and transitions](client-status-policy.md); invitation expiry alone does not change account status.

If owner creation finds an existing canonical email, report a conflict to the authorized owner instead of creating another Client. Re-invitation of an eligible unclaimed record is a separate action; existing claimed accounts use the recovery flow.

If public self-registration encounters an owner-created, unclaimed record, it must use this invitation/claim flow rather than create a duplicate. An unverified registration request must never overwrite that record's profile or establish credentials chosen by the requester.

## Invitation safeguards

- Generate tokens from at least 32 cryptographically random bytes. Bind the verification record to the Client ID, canonical email, and invitation purpose; never trust a client-supplied ID or email as proof of ownership.
- Persist only the token digest in the verification record, together with expiry and consumed or revoked state. Credentials and token storage do not belong in client response schemas.
- Compare expiry using server UTC time. A token is invalid at or after its expiry time.
- Reissuing an invitation revokes all earlier invitations for that Client. Only the latest invitation may be redeemed.
- Changing the target email invalidates invitations for the old address. The bound email must still match the Client's current email when redeeming.
- Consume tokens atomically so two concurrent redemption requests cannot both succeed. Invalid, expired, revoked, or used tokens must not change account data.
- Rate-limit invitation issuance, resends, and redemption attempts. Exact rate limits will be set with the authentication implementation.
- Build invitation URLs from a configured, trusted application origin, not untrusted request headers. Use HTTPS outside local development.
- Do not log raw tokens or invitation URLs, expose them through public APIs, or allow them to leak through referrers or third-party content on the claim page.

## Email changes and public responses

- Apply the same canonicalization and uniqueness rules to email changes. Require the authorized account-change flow and verification of the new address; keep the existing verified address until the change succeeds.
- Recheck uniqueness when committing the verified change. A conflict must leave the current address and account ownership unchanged.
- Issue an email-change verification record with a 24-hour expiry and one-time use. Opening the verification link does not change the address or revoke sessions.
- On successful redemption, atomically swap the canonical `Client.email`, set `identity.email_verified_at` to the server's current UTC time, consume the change token, increment `identity.session_version`, and revoke all login sessions. No other account/cooperation state may change.
- Do not reuse or revive old sessions. The browser and every other device must sign in again with the new canonical address.
- An expired, reused, superseded, or conflicting change is a no-op for the address and sessions. A concurrent uniqueness conflict or stale state rolls back the full change.
- Public registration, invitation-request, and resend endpoints must respond to requests containing syntactically valid addresses with a neutral acknowledgment that does not reveal whether a Client exists. The acknowledgment must not claim that an account was created or an email was delivered.
- Invalid input, invalid or expired invitations, rate limits, and service failures must produce appropriate errors. Record operational failures without logging passwords, raw tokens, or invitation links.
- Authorized owner interfaces may show duplicate-email errors. Unauthenticated public responses must not reveal client profiles, order history, or account/cooperation states.

## Acceptance examples for implementation

| Scenario | Required outcome |
| --- | --- |
| Normalize ` Alice@Example.COM ` | `alice@example.com` |
| Normalize an already canonical address twice | The value remains unchanged. |
| Compare `alice@example.com` and `ALICE@example.com` | They identify the same canonical address. |
| Compare `first.last@example.com` and `firstlast@example.com` | They remain distinct addresses. |
| Compare `alice+work@example.com` and `alice@example.com` | They remain distinct addresses. |
| Submit an empty address or `alice @example.com` | Reject the invalid input. |
| Register an email already held by an unclaimed or ended-cooperation Client | Do not create another Client or overwrite the existing record. |
| Two concurrent attempts create Clients with the same canonical email | At most one Client is created. |
| Redeem a valid invitation | Preserve the Client ID and history; the recipient chooses the password. |
| Merely open an invitation link | Do not consume the token or change account state. |
| Redeem at the 24-hour expiry boundary, reuse a token, or use a superseded token | Reject without modifying the account. |
| Redeem after the bound email changes or with another Client ID | Reject without modifying either account. |
| Two concurrent attempts redeem one invitation | At most one redemption succeeds. |
| A verified email change conflicts with another Client | Preserve the original email and ownership. |

## Still pending

Credential/role storage is defined in the [authentication storage](auth-storage.md) contract, including invitation, recovery, and email-change tokens and the rule that a client's email lives only in `Client.email`. The owner account is created by the [operator command](owner-account.md), which rejects an email used by a Client. Verified email-change requests and redemption are implemented in `v_web.email_change` and exposed through the client and owner routes; successful changes revoke every session and require fresh login. The validation library and supported email syntax are defined in the [client schemas](client-schemas.md#email-normalization) and implemented by `v_web.email_address.normalize_email`. Client status values and defaults follow the [status policy](client-status-policy.md), and the session mechanism follows the [frontend and authentication policy](frontend-auth-policy.md). Login, order access, reactivation, and erasure after ending cooperation follow the approved [lifecycle policy](client-cooperation-policy.md).

Self-registration, email ownership verification, and duplicate handling are implemented as described in [self-registration](registration.md). The invitation/claim flow for owner-created clients is implemented as described in [client invitations](client-invitations.md). Password recovery and login/recovery rate limits are implemented; rate limits for invitation and verification endpoints remain pending.
