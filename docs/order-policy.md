# Order fields and lifecycle

Agreed on 2026-11-27, with the Project contract confirmed on 2026-12-06. Project and Order models and migrations exist. Request and response schemas are defined in `v_web.schemas`. Authenticated client submission, private order reads, and own-new-order cancellation are implemented in `v_web.web.orders`. Client-facing pages are available at `/orders` and `/orders/new`; private owner order review, details, status history, and lifecycle actions are available at `/owner/orders/manage`.

## First-delivery scope

An order is a private request for work from an authenticated client. It may concern one existing portfolio Project or describe custom work with no portfolio reference.

The first version has no budget, deadline, or online-payment fields or workflows. It covers submission, private reads, and the status actions below. General editing of submitted order content and reassignment to another client are not approved by this agreement.

Selecting a Project does not replace the required request description, create a new Project, or make the order public. Order status and portfolio development status are independent.

## Project contract

The first Project record contains `id`, `title`, `description`, `status`, `visibility`, `created_at`, and `updated_at`. `status` is `ongoing` or `completed`; `visibility` is `public` or `hidden`. Both status and visibility must be explicitly supplied when creating a Project; no implicit defaults are chosen. Title and description must be non-blank. Public projects are listed at `/projects` and have public detail pages at `/projects/{project_id}`; both surfaces exclude hidden projects.

The owner manages Projects through the private `/owner/projects/manage` pages. Creation and editing accept only title, description, status, and visibility. Status and visibility are explicit selections, and visibility changes immediately control public listing and detail access. There is no project deletion page; deleting a Project referenced by an Order is restricted by the database foreign key and must not cascade-delete Orders. Hiding a Project changes only its visibility and does not affect linked Orders.

## Field contract

"Required" refers to a persisted record. A client-facing submission accepts only `title`, `description`, and optional `project_id`; the server supplies the other fields.

| Field | Intended type | Required | Purpose and source |
| --- | --- | --- | --- |
| `id` | Integer | Yes | Database-generated primary key. |
| `client_id` | Integer foreign key | Yes | References `Client.id`; determined from the authenticated client, not supplied by that client. |
| `project_id` | Integer foreign key or null | No | References an existing, selectable `Project.id`. Null means custom work without a portfolio reference. |
| `title` | String | Yes | Short request title supplied by the client. |
| `description` | String | Yes | Description of the requested work supplied by the client. |
| `status` | Order status enum | Yes | One of `new`, `in_progress`, `completed`, or `cancelled`; initially `new`. |
| `created_at` | UTC datetime | Yes | Creation time assigned by the server. |
| `updated_at` | UTC datetime | Yes | Last actual change time assigned by the server. Initially equals `created_at`. |
| `closed_at` | UTC datetime or null | No | Time of the most recent transition into a closed status; null while the order is open. |

Both text inputs must contain non-whitespace content. The request schema trims leading and trailing whitespace, rejects control characters and lone surrogates, and enforces a maximum of 120 characters for `title` and 5,000 characters for `description`. Lengths are counted after trimming; inputs are rejected rather than silently truncated.

One client may have multiple orders, and multiple orders may reference the same Project. Reject invalid or unauthorized project references rather than silently converting them to custom work. Do not use a fabricated Project ID for a standalone request.

Client-facing submissions must not assign `id`, `client_id`, `status`, or timestamps; `project_id` is the only accepted reference input. Any future owner-on-behalf submission route must validate the selected client separately and enforce the same cooperation restrictions.

`OrderCreate` accepts only `title`, `description`, and optional `project_id`, and rejects all unknown/server-managed fields. `project_id` must be a positive integer when supplied; submission requires an existing Project with `visibility = public`. Hidden and nonexistent Projects are both rejected. Validation errors hide submitted input. `OrderRead` contains the persisted order fields, including its private `client_id`; return it only to the owning client or authorized site owner.

Authenticated clients submit JSON with `POST /clients/me/orders` or the server-rendered form at `GET`/`POST /orders/new`, list their orders with `GET /clients/me/orders` or the private `/orders` page, and read one order with `GET /clients/me/orders/{order_id}`. The server assigns the authenticated client's ID, initial `new` status, and UTC timestamps. Submission is permitted only during active cooperation. A client's own order query is used for both list and detail reads; requesting another client's order returns the same not-found response as an unknown order. Ended clients retain access to their own order history but cannot submit new orders. These operations use the authenticated writer transaction so submission is serialized with cooperation-ending actions.

The owning client cancels an order with the CSRF-protected `POST /clients/me/orders/{order_id}/cancel` action or the cancel form on `/orders`. It changes only `new` orders to `cancelled`; an order belonging to another client is reported as not found, and other statuses are rejected without changes. Retrying cancellation of the same already-cancelled order succeeds as a no-op, preserving timestamps and avoiding duplicate history. A real cancellation atomically sets `updated_at` and `closed_at` to the server's UTC time and records an `order_transition` event with the actor, old/new statuses, and transition time. The event is private and is removed if the associated order is erased.

The owner reviews orders through the private, paginated `GET /owner/orders` endpoint, which accepts optional `status`, `page` (default 1), and `page_size` (default 20, maximum 100) filters, and reads one order through `GET /owner/orders/{order_id}`. CSRF-protected action endpoints are `POST /owner/orders/{order_id}/start`, `/complete`, `/cancel`, and `/reopen`. They implement only the transitions in the table below: start accepts only `new`, complete only `in_progress`, cancel `new` or `in_progress`, and reopen only `completed` or `cancelled`. Each action has a same-result retry no-op; the start and reopen actions remain distinct, so a stale start cannot reopen a cancelled order. Starting or reopening additionally requires active client cooperation. A real transition uses a conditional status update and atomically records the private event and timestamps; entering a closed status sets `closed_at`, while reopening clears it. Invalid transitions return a conflict without changing the order.

## Status meanings

| Status | Meaning | Blocks ending cooperation? |
| --- | --- | --- |
| `new` | Submitted request that has not entered work. | Yes |
| `in_progress` | Work is underway. | Yes |
| `completed` | Work is recorded as finished. | No |
| `cancelled` | Request or work was explicitly cancelled. | No |

`completed` and `cancelled` are closed states for the cooperation check, not permanently immutable states: the owner may explicitly reopen them under the conditions below.

## Allowed transitions

| From | To | Authorized actor | Conditions |
| --- | --- | --- | --- |
| `new` | `in_progress` | Site owner | Cooperation is ongoing; explicitly start work. |
| `new` | `cancelled` | Site owner or the client who owns the order | The order is still `new` when the cancellation is applied. |
| `in_progress` | `completed` | Site owner | Explicitly complete the work. |
| `in_progress` | `cancelled` | Site owner | Explicitly cancel the work. |
| `completed` | `in_progress` | Site owner | Explicitly reopen; cooperation is ongoing. |
| `cancelled` | `in_progress` | Site owner | Explicitly reopen; cooperation is ongoing. |

No other transitions are allowed. In particular, `new -> completed`, `completed -> cancelled`, `cancelled -> completed`, and any transition back to `new` are rejected.

Clients may only perform the own-order cancellation shown above. Starting, completing, reopening, and cancelling work already in progress are owner-only actions. All client actions require normal authentication and account eligibility; a client cannot act on another client's order.

Cancellation changes status; it does not delete the order. Reopening preserves its ID, client, project reference, request content, and history. No order transition automatically changes cooperation or account access status.

## Timestamps, history, and concurrent requests

- Creation sets `status = new`, equal server UTC creation/update times, and `closed_at = null`.
- Entering `completed` or `cancelled` sets `closed_at` to server UTC time. Reopening clears `closed_at`; a later closure sets a new value while the previous transition remains in history.
- Apply a real status change, its timestamps, and a private history event atomically. Record only the necessary order/actor references, old and new statuses, and transition time. Keep this history in application storage, not in the repository's `WORK_LOG.md`.
- Authorized retries that do not change the current state must not rewrite timestamps or duplicate history. Repeating cancellation of one's own already-cancelled order is a no-op, not permission to cancel an order in another state.
- Check authorization even for no-op requests. Unknown statuses, forbidden actions, and invalid transitions must produce an error without changing the order.
- Preserve the intended action and expected source state when applying a transition. A stale request to start a `new` order must not be reinterpreted as permission to reopen an order that another request has just cancelled.
- Serialize or conditionally apply competing transitions against the current persisted state. For example, a client cancellation and an owner start request against the same `new` order cannot both succeed.
- Coordinate creation, starting, and reopening with cooperation changes according to the [client lifecycle policy](client-cooperation-policy.md). Ended cooperation must not acquire newly opened work through a stale session or a concurrent request.

## Project dependency and privacy

- The Client and Project tables are created before the Order table introduces its foreign keys. Do not add an unconstrained Project ID or a reference to a table that does not exist.
- Public portfolio pages list and detail only Projects whose visibility is `public`; an empty Project table still permits standalone orders.
- Hiding a Project does not affect its Orders; deleting a referenced Project is rejected. Changing an Order's status does not change the Project's development status.
- Orders, descriptions, and status history remain private to the owning client and authorized site owner, even when linked to a public Project. The public visitor-support assistant must not receive them.
- Apply the approved client retention/erasure policy to identifiable order information and history. Linking an order to a portfolio Project does not justify keeping private client data beyond that policy.

## Acceptance examples for implementation

| Scenario | Required outcome |
| --- | --- |
| Submit non-empty title/description with no Project | Create a standalone `new` order for the authenticated client with `project_id = null`. |
| Submit a permitted existing Project reference | Create a linked order; preserve the client's request title and description. |
| Submit an invalid or unauthorized Project reference | Reject; do not silently create a standalone order. |
| Submit blank required text or attempt to assign ownership/status/timestamps | Reject without creating an order. |
| Owner starts a `new` order | Move to `in_progress`; keep `closed_at = null`. |
| Client cancels their own `new` order | Move to `cancelled`, set `closed_at`, and retain the record. |
| Client cancels another client's order or an `in_progress` order | Reject without changing it. |
| Owner completes or cancels `in_progress` work | Move to the selected closed state and record its closure time. |
| Owner attempts an unlisted transition | Reject without changing state, timestamps, or history. |
| Owner reopens a closed order during ongoing cooperation | Move to `in_progress`, clear `closed_at`, and retain identity and prior history. |
| Owner attempts reopening after cooperation has ended | Reject; require separate cooperation reactivation first. |
| Retry a successfully applied status action while its resulting state is unchanged | Do not duplicate events or change timestamps. |
| Client cancellation races with owner start | At most one succeeds; a stale start must not silently become a reopening. |
| End cooperation while any `new` or `in_progress` order exists | Reject the cooperation change. |
| End cooperation with only `completed` or `cancelled` orders | Orders do not block ending cooperation. |

## Remaining work

Project fields and visibility/deletion rules are implemented as the contract above. Credential/role storage is defined in the [authentication storage](auth-storage.md) contract. Client status values and defaults follow the [status policy](client-status-policy.md); the frontend and session mechanism follow the [frontend and authentication policy](frontend-auth-policy.md). Request/response schemas, private client profile and order pages, client submission and cancellation, and owner order review/status pages are implemented. Tests cover ownership, selectable project references, validation, allowed and rejected transitions, timestamps and history, concurrent cancellation/start and submission/cooperation-ending requests, and cooperation-ending behavior with open and closed orders.
