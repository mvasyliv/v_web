# Authentication storage

Agreed on 2026-11-28. This document fixes where credentials, roles, verification evidence, login sessions, and one-time tokens are stored, and how an authenticated identity maps to a Client. The tables and migration `0002_authentication` are implemented in `v_web.models.auth`. See [password hashing](password-hashing.md), [owner account](owner-account.md), [self-registration](registration.md), [client invitations](client-invitations.md), and [login and logout](frontend-auth-policy.md#using-login-and-logout) for the implemented flows. Password recovery is implemented.

## Approved decisions

| Area | Decision |
| --- | --- |
| Credential and role storage | One `identity` table for every authenticated principal, with a `role` of `owner` or `client`. |
| Mapping to Client | A client identity references its Client through a unique `client_id`, giving 1:1 mapping. The `client` table and the approved [Client field contract](client-fields.md) are unchanged. |
| Owner | Exactly one owner. The database refuses a second `role = 'owner'` row. The owner has no Client record and stores its own login email on the identity. It is created only through the [operator command](owner-account.md). |
| Client email | Stored only in `Client.email`; a client identity has no email of its own, so the two cannot drift apart. |
| Sessions and tokens | Separate `auth_session` and `auth_token` tables. Only SHA-256 digests are stored, never raw tokens. |
| Revocation | Individual revocation uses `revoked_at`; bulk revocation also bumps `identity.session_version`. |

## Entities

```text
client 1 ──── 0..1 identity (role = 'client', client_id unique)
                    identity (role = 'owner', client_id NULL; at most one row)
identity 1 ──── * auth_session   (ON DELETE CASCADE)
identity 1 ──── * auth_token     (ON DELETE CASCADE)
```

`identity.client_id` uses `ON DELETE RESTRICT`: a Client cannot be deleted while an identity references it. Erasure must remove the identity (which cascades to its sessions and tokens) before deleting the Client, as required by the [cooperation lifecycle policy](client-cooperation-policy.md#erasure-and-identity-boundaries).

These are login sessions, distinct from the request-scoped SQLModel database sessions described in the [database documentation](database.md#request-scoped-sessions).

## `identity`

| Column | Rule |
| --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT`; never reused. |
| `role` | `owner` or `client` (`ck_identity_role`). Public registration only ever creates `client`. |
| `client_id` | Nullable, unique foreign key to `client.id`. |
| `email` | Owner login email only; canonical (`ck_identity_email_canonical`) and unique. `NULL` for clients. |
| `password_hash` | Argon2id PHC string, never a plaintext password (`ck_identity_password_hash_argon2id` requires the `$argon2id$` prefix). `NULL` for a client who has not yet set a password; required for the owner. |
| `email_verified_at` | Time the identity's current email was verified; `NULL` until then. For clients it refers to `Client.email`. |
| `session_version` | Integer starting at 1 (`>= 1`). Sessions issued under an older value are invalid. |
| `created_at`, `updated_at` | Server-assigned UTC timestamps; `updated_at` changes on every `UPDATE`. |

`ck_identity_role_shape` ties the role to the other columns: an owner has no `client_id` and must have an email and a password hash; a client must have a `client_id` and no email. `uq_identity_single_owner` is a partial unique index on `role` where `role = 'owner'`.

## `auth_session`

One row per login. The cookie carries only the opaque token; the row stores its digest.

| Column | Rule |
| --- | --- |
| `identity_id` | Required foreign key, `ON DELETE CASCADE`, indexed. |
| `token_digest` | Unique lowercase 64-character hex SHA-256 digest (`ck_auth_session_token_digest_sha256`); a raw URL-safe token cannot satisfy it. |
| `session_version` | Copy of `identity.session_version` at issue time (`>= 1`). |
| `created_at` | Login time. |
| `last_activity_at` | Initialized to `created_at`; never earlier (`ck_auth_session_activity_not_before_creation`). |
| `expires_at` | Absolute deadline, after `created_at` (`ck_auth_session_expires_after_creation`). The service sets it to login time plus 12 hours. |
| `revoked_at` | `NULL` while not individually revoked. |

The 12-hour and 30-minute limits stay in configuration and services rather than in the schema, so changing them does not require a migration.

## `auth_token`

Single-use tokens for the invitation, email-verification, and password-reset flows.

| Column | Rule |
| --- | --- |
| `identity_id` | Required foreign key, `ON DELETE CASCADE`, indexed. The Client ID binding comes from `identity.client_id`. |
| `purpose` | `invitation`, `email_verification`, `email_change`, or `password_reset` (`ck_auth_token_purpose`). |
| `email` | Canonical email the token proves control of (`ck_auth_token_email_canonical`). Redemption must still match the current email. |
| `token_digest` | Unique lowercase 64-character hex SHA-256 digest (`ck_auth_token_token_digest_sha256`). |
| `created_at`, `expires_at` | `expires_at` must be after `created_at`. The invitation service sets 24 hours. |
| `consumed_at`, `revoked_at` | Both `NULL` while the token is usable; a token cannot be both consumed and revoked (`ck_auth_token_not_consumed_and_revoked`). |

`uq_auth_token_active_invitation` is a partial unique index allowing one unconsumed, unrevoked `invitation` per identity, which enforces that only the latest invitation can be redeemed. An expired but unrevoked invitation still occupies the slot, so the issuing service must revoke earlier invitations in the same transaction before inserting a new one. Self-registration issues `email_verification` tokens that expire after 24 hours and revokes earlier ones in the service when it reissues, so only the latest can be redeemed (see [self-registration](registration.md#tokens)). Verified email changes use the separate `email_change` purpose, revoke earlier email-change tokens, and expire after 24 hours. Password recovery revokes earlier reset tokens for the identity and permits only the latest 24-hour reset token to be redeemed.

## Service responsibilities

The schema is a backstop. These rules need transactional enforcement by the services that use the tables:

- **Creation.** Every Client is created together with exactly one client identity in the same transaction. Both creation paths start with `account_status = pending_activation`; an owner-created Client has no `password_hash`, and self-registration stores the hash of the submitted password. A registration for an existing unclaimed Client must not create or change credentials.
- **Activation readiness.** A client account is ready only when its identity has `password_hash` and `email_verified_at` set. The `pending_activation` to `active` transition checks this and the current status atomically with the change, under the [status policy](client-status-policy.md). Do not trust submitted verification flags.
- **Valid session.** A request authenticates only when the digest matches a row that is not revoked, `now` is before `expires_at` and before `last_activity_at` plus 30 minutes, `auth_session.session_version` equals `identity.session_version`, and the current account state still permits access. Compare times in UTC.
- **Bulk revocation.** A completed password reset, a verified email change, and an owner block each increment `identity.session_version` and set `revoked_at` on the identity's sessions in one transaction. Login re-reads the version inside the transaction that inserts the session, so a concurrent credential/address change or block cannot leave a valid session behind. Unblocking does not restore old sessions.
- **Rotation.** Login creates a fresh token and revokes the browser's previous session.
- **Authorization.** Protected operations derive role and Client ownership from the validated server-side principal. Owner actions require `IdentityRole.OWNER`; client actions require `IdentityRole.CLIENT` with `principal.client_id == target_client_id`. Cookies do not carry roles or Client IDs.
- **Email consistency.** Owner emails and Client emails are compared after the same [normalization](client-email-policy.md#email-normalization). The database cannot enforce uniqueness across the two tables, so owner creation and client creation or email change must reject an address already used by the other. Whenever `Client.email` changes, `email_verified_at` must be updated in the same transaction, and the verified change must increment `session_version` and revoke all sessions before any success response. The address remains unchanged until verification succeeds.
- **Token redemption.** Redeem a token atomically by updating `consumed_at` only where it is still `NULL`, not revoked, and not expired. Invitation and password-reset tokens are issued only for the identity that owns the bound email.
- **Activity updates** must never move `last_activity_at` backward or revive a revoked or expired session.
- **Erasure.** Delete the identity (and with it sessions and tokens) before the Client.

## Not part of this schema

[Owner block/unblock events](client-status-policy.md#managing-client-access) are stored in `account_transition` starting with revision `0003_account_transition`. Verified email changes use the `email_change` token purpose introduced in revision `0004_email_change_token_purpose`.
