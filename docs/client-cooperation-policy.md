# Client cooperation lifecycle

Agreed on 2026-11-27. This document defines behavior only; the database, endpoints, pages, and retention jobs remain unimplemented.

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
- On a successful end, atomically set `cooperation_status` to `ended`, set `cooperation_ended_at` to the server's current UTC time, update `updated_at`, and record the transition in private lifecycle history. Do not change `account_status`, credentials, or order records.
- Repeating an already-completed end operation is idempotent: preserve the original end time, retention deadline, and history event.
- Owner-authorized reactivation atomically sets `cooperation_status` to `active` on the same retained Client, clears `cooperation_ended_at`, updates `updated_at`, and records a separate history event. A repeat reactivation must not modify timestamps or create another transition event.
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

The 24-month period is a product decision, not a legal-compliance determination. Required document-retention periods and backup procedures must be established before public use.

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

Legal retention exceptions and backup procedures remain explicit tasks in [TASKS.md](../TASKS.md). Credential and session storage is defined in the [authentication storage](auth-storage.md) contract, including the order in which authentication data is removed before a Client is erased. Client states and defaults are approved in the [status policy](client-status-policy.md), order fields and transitions in the [order policy](order-policy.md), and the frontend/session mechanism in the [authentication policy](frontend-auth-policy.md). Database/API/UI implementation and enforcement of these policies are still pending.
