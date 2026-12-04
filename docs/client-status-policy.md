# Client account and cooperation statuses

Agreed on 2026-11-27. This contract fixes the status values, defaults, and guarded transitions for Client records. `v_web.models.client` implements the enums and [database value constraints](database.md#client-table). Both creation paths enforce the defaults and activation rules. Login and protected requests check current eligibility. Owner blocking and unblocking are implemented; cooperation transitions remain a separate task.

## Independent enum types

Use separate `AccountStatus` and `CooperationStatus` types, with the exact lowercase string values below in storage and API responses. Do not combine them into one generic status enum.

### AccountStatus

| Value | Meaning |
| --- | --- |
| `pending_activation` | Onboarding is incomplete: the current email is not verified or a client-established password is missing. Normal client login is not allowed. |
| `active` | Email verification and password setup are complete, and the account is eligible for normal login. |
| `blocked` | The owner has prohibited client account access. This restriction takes precedence over completed verification and password setup. |

There is no separate `invited` value. Invitation delivery and expiry belong to the invitation workflow, not to the account status enum. `expired`, `deleted`, and `archived` are not account status values either.

### CooperationStatus

| Value | Meaning |
| --- | --- |
| `active` | Cooperation is ongoing; an otherwise eligible client may place orders. |
| `ended` | Cooperation has explicitly ended; new orders are forbidden, but account access is governed separately. |

There is no `pending_approval` stage in the first version. New clients do not need separate owner approval to place orders after their account becomes active.

## Initial states

| Creation path | `account_status` | `cooperation_status` | `cooperation_ended_at` |
| --- | --- | --- | --- |
| Self-registration | `pending_activation` | `active` | null |
| Client created by the owner | `pending_activation` | `active` | null |

- Assign these defaults on the server for both paths, consistently in models and database defaults. Do not accept status values from public registration or profile-editing requests.
- Creating a record or sending an email is not proof of email ownership. An owner-created client must still complete the approved invitation/password-setup flow.
- The initial cooperation status does not authorize login or order submission while account activation is incomplete.
- These defaults concern customer Client records. They do not grant owner privileges; the separate owner identity is defined by the [authentication storage](auth-storage.md) contract and created through the [owner account](owner-account.md) command.

## Activation readiness

An account is ready for activation only when the server has verified ownership of its current canonical email and securely stored a password established by that client through an approved flow.

Do not trust submitted `email_verified` flags, status fields, or a site owner's assertion that an address is correct. Verification metadata and credentials are stored in the separate `identity` table defined in the [authentication storage](auth-storage.md) contract; this policy does not add them to the approved Client profile fields.

After the final activation requirement is satisfied, the server transitions a `pending_activation` account to `active` without another owner-approval step. Check readiness and the current status atomically with the onboarding changes. A concurrent block must not be overwritten by an activation based on an older state.

Normal login still requires valid credentials and current account eligibility. A persisted `active` value is not permission to ignore missing verification or credentials: reject access and report an invariant failure instead of silently repairing inconsistent data.

## Account transitions

| From | To | Trigger | Required condition |
| --- | --- | --- | --- |
| `pending_activation` | `active` | Successful server-controlled activation flow | Current email is verified, password is established, and the current status is still `pending_activation`. |
| `pending_activation` | `blocked` | Authorized owner blocks the account | Explicit owner action. |
| `active` | `blocked` | Authorized owner blocks the account | Explicit owner action. |
| `blocked` | `active` | Authorized owner unblocks the account | The server rechecks that activation requirements are complete. |
| `blocked` | `pending_activation` | Authorized owner unblocks the account | Email verification or password setup is still incomplete. |

- Only the owner may block or unblock an account. When unblocking a currently blocked account, recompute the target from current readiness; do not blindly restore a cached previous status or use unblocking as a shortcut to activate a pending account.
- Blocking revokes existing sessions under the [authentication policy](frontend-auth-policy.md). Unblocking does not restore revoked sessions or sign the client in automatically.
- Preserve credentials, verification evidence, cooperation state, `cooperation_ended_at`, and orders when blocking or unblocking. Account restriction is not termination of cooperation or data erasure.
- Verification, invitation redemption, password recovery, and cooperation reactivation must never remove an owner-imposed block.
- A successful verified email change must not change account or cooperation status. It must keep the old address until verification succeeds, then atomically replace the canonical address, refresh verification evidence, revoke all sessions, and require fresh login.
- No generic profile update or owner status dropdown may bypass the guarded activation flow. Other account transitions are not approved; in particular, the current email-change flow keeps the verified address until its replacement is verified rather than demoting an active account.
- Apply an actual status change, any required session revocation, `updated_at`, and a minimal private transition event atomically. Authorized retries that make no state change must not rewrite timestamps or duplicate events. Token expiry and single-use checks still apply to activation requests.
- A manual block has no automatic expiry in this version. Temporary login rate limits are separate controls and must not silently turn an account into `blocked`.

## Cooperation transitions

| From | To | Trigger | Required effect |
| --- | --- | --- | --- |
| `active` | `ended` | Authorized owner ends cooperation | Require no orders in `new` or `in_progress`; set the current UTC end time and record the transition. |
| `ended` | `active` | Authorized owner restores cooperation | Keep the retained Client, clear the current end time, and record reactivation. |

Apply all idempotency, concurrency, and retention rules from the [cooperation lifecycle policy](client-cooperation-policy.md). These transitions do not change `account_status`, create a session, or remove a block.

Require `cooperation_ended_at` to be null when cooperation is `active` and non-null when it is `ended`. Keep old end/reactivation events in private history according to the retention policy, not in the current timestamp field.

## Client-facing eligibility matrix

A "Yes" below means eligible only with valid credentials or a valid session, current verification/credential readiness, and ownership of the requested data. The table describes client actions, not the owner's administrative access to client records.

| `account_status` | `cooperation_status` | Eligible for login and own profile/history | May submit new orders |
| --- | --- | --- | --- |
| `pending_activation` | `active` | No | No |
| `pending_activation` | `ended` | No | No |
| `active` | `active` | Yes | Yes |
| `active` | `ended` | Yes | No |
| `blocked` | `active` | No | No |
| `blocked` | `ended` | No | No |

All six combinations are valid persisted states. Owner operations retain their separate role and domain checks; a customer's state never grants or removes the owner's own authentication privileges. Administrative account actions require the owner role. Client data access requires the owner role or an exact client-ID ownership match.

## Boundaries and acceptance examples

- Reject unknown status values and cross-enum values in schemas and database constraints; do not silently substitute a default for invalid data.
- Invitation and session expiry do not change `account_status`: pending accounts remain pending, active accounts remain active, and blocked accounts remain blocked. An expired session requires another login; neither timer changes cooperation or releases the canonical email.
- Completing activation for a retained client whose cooperation has ended may make the account active, but must leave cooperation ended and preserve its retention deadline.
- A password reset or login must not reactivate cooperation. Owner cooperation reactivation must leave a blocked account blocked.
- Account changes update only their relevant state and metadata; do not overwrite cooperation changes from a stale copy of the Client record.
- Data erasure removes the live record according to the retention policy; do not introduce a `deleted` status or fabricate an email to keep a placeholder Client.

| Scenario | Required outcome |
| --- | --- |
| Create a Client through either registration path | Persist `pending_activation`, `active`, and a null cooperation end time. |
| Only email verification or only password setup is complete | Remain pending; deny normal client login and order submission. |
| Complete both activation requirements on a pending account | Transition the account to `active`; preserve cooperation and identity. |
| Activation races with an owner block | Do not overwrite the block or issue access based on stale pending state. |
| Owner unblocks a ready account | Return to `active`; require fresh login. |
| Owner unblocks an unready account | Return to `pending_activation`; finish onboarding before login. |
| An invitation or session expires | Preserve both statuses, including any owner-imposed block; do not create or release a Client record. |
| End cooperation for an active account | Keep `account_status = active`, set cooperation to `ended`, and preserve eligible profile/history access. |
| Restore cooperation for a blocked account | Set cooperation to `active`, but leave the account blocked and sessions revoked. |
| Submit `ended` as an account status or `blocked` as a cooperation status | Reject the invalid value without modifying the record. |
| Edit profile data or encounter a rate limit | Do not change either status implicitly. |

## Remaining work

Credential, role, and verification storage is defined in the [authentication storage](auth-storage.md) contract. Invitation redemption activates a pending, unblocked account as described in [client invitations](client-invitations.md#redemption). Verified email changes revoke all sessions after success and require fresh login; the email-change endpoints remain separate implementation work. Input validation rules are defined in the [client schemas](client-schemas.md). Automatic cleanup of never-activated records must not be inferred from invitation/session expiry; any additional cleanup policy needs separate approval.

## Implementation notes

[Self-registration](registration.md) and [invitation acceptance](client-invitations.md#redemption) use `v_web.onboarding` in the token redemption transaction. A conditional `UPDATE` activates only a pending Client whose current email matches the token and whose linked client identity has both verification evidence and a password hash. A ready but blocked Client can complete onboarding without a Client update. Any other failed guard rolls back token consumption and identity changes.

Neither flow creates a session. Activation events remain deferred to the history task.

### Managing client access

After running `uv run alembic upgrade head`, sign in as the owner and open `/owner/clients/{client_id}/access`. The page shows the target client's identity and current account status. Only submitting the displayed **Block account** or **Unblock account** form changes access. Its CSRF token is bound to the current owner session, client ID, and action.

The owner session check reserves the SQLite writer before reading client readiness. A real transition writes `account_transition` (client ID, owner identity ID, previous/new account status, UTC time) in the same transaction as the status, timestamp, and any session revocation. Retrying an already-applied action leaves those records untouched. An unblocked client must sign in again after completing any outstanding onboarding.
