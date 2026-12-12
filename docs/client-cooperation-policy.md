# Client cooperation lifecycle

Agreed on 2026-11-27. Ending and reactivating cooperation are implemented as owner-only operations; both changes are recorded in private lifecycle history. Retention and erasure jobs remain pending.

## Approved decisions

| Area | Policy |
| --- | --- |
| Login and profile | Ending cooperation does not disable login. An otherwise authorized client can view their own order history and edit permitted contact fields. |
| New orders | No new orders are allowed until cooperation is explicitly restored. |
| Open orders | All open orders must first be completed or explicitly cancelled. Ending cooperation must not cancel orders automatically. |
| Reactivation | Only the site owner can restore cooperation. Reuse the retained Client record and preserve its history. |
| Retention | Retain personal data for 24 calendar months after the current end of cooperation, unless an earlier verified erasure request applies or a documented legal obligation requires specific data to be retained. |
| Erasure outcome | Remove the Client profile, authentication data, and associated personal data. Only genuinely anonymous aggregate statistics may remain, apart from separately justified legal records. |

## Ending and restoring cooperation

- The owner performs lifecycle changes through authorized operations, not unrestricted profile edits.
- Ending cooperation requires that no non-terminal orders exist. If any remain open, reject the operation with an explanation for the authorized owner; leave the client and orders unchanged.
- `POST /owner/clients/{client_id}/cooperation/end` performs the operation. It runs in the owner-authenticated writer transaction, checks for `new` or `in_progress` Orders, and rejects with HTTP 409 if any are found.
- On a successful end, atomically set `cooperation_status` to `ended`, set `cooperation_ended_at` to the server's current UTC time, update `updated_at`, and record one `cooperation_transition` event. Do not change `account_status`, credentials, or order records.
- Repeating an already-completed end operation is idempotent: preserve the original end time, retention deadline, and history event.
- `POST /owner/clients/{client_id}/cooperation/reactivate` performs owner-authorized reactivation. It atomically sets `cooperation_status` to `active` on the same retained Client, clears `cooperation_ended_at`, updates `updated_at`, and records a separate history event. The confirmation form is private and CSRF-protected.
- A repeat reactivation must not modify timestamps or create another transition event.
- Past end and reactivation events remain in private history while the related personal data is retained. Record only the necessary client/actor references, transition, and UTC time. These are runtime application records, not entries containing client information in the repository's `WORK_LOG.md`.
- Reactivation does not remove an independent account block or bypass email verification. An erased Client cannot be reactivated.
- Profile edits, email changes, registration attempts, invitations, password recovery, and ordinary login must not reactivate cooperation.

Use the separate enums in the approved [Client status policy](client-status-policy.md). Both registration paths start with `account_status = pending_activation` and `cooperation_status = active`. Account activation still requires verified email and a client-established password.

## Access and order enforcement

- Normal authentication, email verification, account restrictions, ownership checks, and session expiry still apply. Ending cooperation alone neither grants access nor invalidates otherwise valid sessions.
- Permitted profile edits remain available after cooperation ends. Email changes follow the approved [email policy](client-email-policy.md).
- Enforce the new-order restriction on the server for every entry point, including owner actions on behalf of a client. Hiding a button or relying on status cached in an old session is insufficient.
- Only the owner may reopen a `completed` or `cancelled` order into `in_progress`, as defined in the approved [order policy](order-policy.md). This creates outstanding work and requires ongoing cooperation.
- Serialize lifecycle changes with order creation and reopening. A concurrent request must not leave ended cooperation with a newly opened order: either the order is created first and ending is refused, or cooperation ends first and the order operation is refused.
- Orders in `new` or `in_progress` block ending cooperation. Orders in `completed` or `cancelled` do not. Apply the approved [order transitions and cancellation permissions](order-policy.md); do not automatically cancel open orders to make the cooperation check pass.

## Retention clock

- Calculate the deadline from the current `cooperation_ended_at`, adding 24 calendar months at the same UTC time. If the resulting day does not exist, use the last valid day of that month.
- Data becomes due for erasure at or after that deadline. For example, an end at `2026-11-27T12:00:00Z` has a deadline of `2028-11-27T12:00:00Z`; an end on `2028-02-29` has its two-year deadline on `2030-02-28`.
- Login, profile edits, invitations, and repeated end requests do not restart the clock.
- Reactivation before erasure cancels cleanup for that ended period. A later end of cooperation starts a new period. Cleanup must serialize with reactivation and recheck the current cooperation state and end timestamp within that operation, rather than delete data using a stale scheduled record.
- Earlier erasure requests require verified identity and owner review. A request is separate from ending cooperation and must not silently cancel orders or be ignored because an order is open; assess outstanding obligations and the data actually required.
- Document applicable legal retention obligations, the specific data they cover, access restrictions, and expiry or review dates before collecting real client data. A legal exception must not become a reason to keep the entire profile indefinitely.

The 24-month period is a product decision, not a legal-compliance determination. It does not replace a legally required retention period, and no such exception has been approved for this application. The operator must not collect real client data until the legal review and the backup/restore configuration below are completed for the actual operation.

### Legal-retention register

The operator has identified Ukraine and the United States as jurisdictions relevant to the intended operation. This is deployment context supplied by the operator, not a legal determination. Before collecting real data, obtain qualified jurisdiction-specific review for the actual operator, service, and data flows in each applicable jurisdiction. Record each approved exception separately with:

- the exact record category and fields retained (not "the client profile");
- the applicable legal citation and the obligation or purpose it supports;
- the retention trigger, duration, and fixed expiry or review date;
- who may access the retained records and the safeguards applied;
- the person approving the entry and the date of the review.

Do not treat a possible or generic obligation as an approved exception. Restrict retained records to the minimum required, separate them from the functioning client account where practicable, and delete or review them on the documented date. If no exception is approved for a data category, apply the ordinary erasure policy. This register is a deployment prerequisite, not legal advice.

### Erasure-request verification

- `POST /clients/me/erasure` accepts a request only through the authenticated client's own account, with verified-email evidence present. The state-changing form is CSRF-protected and stores at most one pending request per client.
- If the client cannot access the account, use a separately reviewed identity-verification process that proves control of the current verified address or otherwise verifies identity; do not treat an unverified email or a request from an unrelated person as sufficient.
- `GET /owner/clients/erasure-requests` lists pending requests for the owner, and `GET /owner/clients/erasure-requests/{client_id}` presents a private review with linked-order counts. The owner must review identity, outstanding obligations, and the legal-retention register before using the CSRF-protected approval action.
- Erase data not covered by an approved exception. For data that is covered, retain only the listed fields in a restricted location until the recorded expiry/review date. Do not deny or indefinitely delay the whole request because one record category must be retained.
- The owner approval removes the pending request as part of the same transaction that erases the live client data. No per-client completion audit is retained by this application after erasure, to avoid keeping linkable personal data; any legally required audit record must first be included in the approved retention register.
- A failed database transaction leaves the request and all client data intact so it can be reviewed and retried. The retention command reports only counts, never client identifiers or addresses.

The authenticated in-account request path is implemented. An assisted request path for clients who cannot access their account is not implemented and requires a separately reviewed identity-verification process. This document does not authorize an unverified email-only deletion flow.

### Backup expiry and restoration

Before real data is stored, select and document the backup system and its maximum retention period, backup frequency, encryption, access controls, expiry behavior, and restoration owner. Configure a finite maximum lifetime for every backup copy and verify that expiry removes copies and sidecars from all configured storage locations.

The operator-declared target is a maximum of 30 days. Record it in deployment configuration as:

```text
V_WEB_BACKUP_RETENTION_DAYS=30
```

This is documentation for the operator's deployment configuration only. The application does not read or enforce this variable, create backups, configure a provider's lifecycle policy, or verify backup expiry. Configure every selected provider and storage location to enforce no more than 30 days, including replicas and sidecars, and test the actual expiry behavior. Until the provider and locations are selected and tested, the 30-day target is not an assurance that copies expire within that period.

Process a verified erasure against the live system promptly, but do not claim that the data has disappeared from backups until every backup containing it has expired or has itself been securely purged. Document the expected final backup-expiry date for each erasure. Keep any erasure tombstone or replay record only as long as needed to prevent a restore from reintroducing erased data, and include that record in the legal-retention review because it may remain linkable to a person.

Restore backups only into an isolated environment. Before making a restored system available, replay all applicable erasures and post-backup security/revocation changes, verify the result, and record the verification. If the operator cannot maintain a lawful, sufficiently protected erasure-replay record, do not restore a backup containing erased data to a live environment; wait for its documented expiry or purge it.

The 30-day target is recorded, but the backup provider, storage locations, provider lifecycle controls, and replay mechanism are not yet selected. Those details must be confirmed and tested against the chosen provider before the lifecycle task or production readiness can be marked complete. Qualified legal review for the identified Ukraine and United States scope and an approved legal-retention register are also outstanding. Erasure execution is disabled by default; the operator may set `V_WEB_ERASURE_ENABLED=1` only after confirming the legal-retention register, provider-enforced finite backup expiry, and the tested erasure replay/restore process. This code does not erase external backup copies or implement legal exceptions; if an applicable exception exists, do not enable cleanup until that specific retention is implemented and reviewed.

The operator command `v-web erase-due-clients` is a read-only preview. Run `V_WEB_ERASURE_ENABLED=1 v-web erase-due-clients --apply` to erase all due records in one transaction. Schedule the command through the deployment's reviewed scheduler; the application does not start a background scheduler. The command can be run again after a failure because a failed transaction rolls back every deletion. The same setting gates owner approval of early-erasure requests.

## Erasure and identity boundaries

- Unless specifically covered by a documented legal obligation, erase the live Client profile, credentials, sessions, invitation/recovery material, identifiable order details, attachments, and client-linked lifecycle history.
- Remove or aggregate related records before deleting the Client so no invalid foreign-key references remain. Do not replace an email with a fabricated placeholder or silently relax the required Client fields to keep a supposedly anonymous profile.
- Retained statistics must have no recoverable connection to the client. Names, emails, phone numbers, free text, client identifiers, email hashes, and reversible pseudonyms are not anonymous statistics.
- Any legally required records are retained separately with restricted access and a defined retention basis, not as a functioning client account.
- Ending cooperation does not release the canonical email. After actual Client erasure, a later registration may use that address but must undergo fresh verification and must not regain the old history, credentials, or sessions.
- Erasure must cover applicable copies and derived data. Define backup expiry and restoration procedures so restoring a backup cannot silently restore an erased account or its access. Do not claim full erasure or anonymity while ignoring recoverable copies.
- Report cleanup failures and retry them; do not mark erasure complete when only part of the required data was removed.

## Acceptance examples for implementation

| Scenario | Required outcome |
| --- | --- |
| End cooperation with no open orders | Record the UTC end time and one history event; preserve account access state and existing order history. |
| End cooperation with any open order | Reject without changing the client or orders. |
| Log in after cooperation ends | Allow normal access to the client's own retained profile/history if the account otherwise qualifies. |
| Log in with an independently blocked account | Reject regardless of cooperation status. |
| Submit or reopen an order while cooperation has ended | Reject, including through owner actions or an existing session. |
| Concurrently create an order and end cooperation | Do not commit an ended state with a new open order. |
| Repeat an end request | Preserve the end timestamp, deadline, and single transition event. |
| Owner restores cooperation before erasure | Preserve Client identity/history, clear the current end time, and record reactivation. |
| Client attempts to reactivate through profile editing | Reject the status change. |
| Claim an invitation or recover a password after cooperation ends | Do not reactivate cooperation or remove a separate account block. |
| Edit a profile or log in near the retention deadline | Do not extend retention. |
| Reach the 24-month deadline | Begin the required erasure process, subject only to documented data-specific legal exceptions. |
| A queued cleanup encounters a reactivated Client | Do not erase data using the obsolete end period. |
| Finish erasure | The old profile, access, and identifiable history are unavailable; only genuinely anonymous aggregates or justified restricted legal records remain. |
| Register the same email after erasure | Create a fresh verified identity without recovering the old client's data. |

## Remaining work

The retention register and backup/restore safeguards above define the required process, but legal review for the actual Ukraine and United States operation, applicable legal exceptions, provider-specific expiry, and erasure replay remain explicit tasks in [TASKS.md](../TASKS.md); do not collect real client data until they are confirmed and tested. Credential and session storage is defined in the [authentication storage](auth-storage.md) contract, including the order in which authentication data is removed before a Client is erased. Client states and defaults are approved in the [status policy](client-status-policy.md), order fields and transitions in the [order policy](order-policy.md), and the frontend/session mechanism in the [authentication policy](frontend-auth-policy.md). Retention/erasure jobs also remain pending.
