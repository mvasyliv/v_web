# Public project assistant

The visitor-support assistant at `/assistant` is a deterministic project finder, not a language-model integration. It requires no provider account or API key and does not invent answers. It searches only the title and description of Projects whose visibility is `public`, then displays matching public records as source-backed results.

## Data boundary

- The assistant route queries only `Project` rows with `visibility = public`.
- It does not import, query, receive, or serialize Client, Identity, Order, or private status-history records.
- Hidden Projects are excluded from both matching and output. A Project becoming hidden is no longer returned by the next request.
- Public Project titles and descriptions are rendered with Jinja autoescaping. Their publication is controlled by the owner through `/owner/projects/manage`.
- The question and result are held only for the current request. The application does not persist the question, maintain a transcript, forward it externally, or log it. The form warns visitors not to include private, account, or order details.
- The public POST form uses the application's anonymous-state CSRF token and is rate-limited to 30 submissions per client IP per 15-minute window.

## Matching and limits

Visitors may enter one question of up to 500 characters. Blank, repeated, file-upload, control-character, overlong, or unknown form fields are rejected without echoing the submitted text. Common request words are ignored; remaining words are matched against public project titles and descriptions. Queries asking for ongoing/current or completed/finished work filter by the corresponding public Project status. If no keyword matches, the page says no public match was found and links to the full project listing. A status-only question lists public projects with that status.

The assistant returns the selected project content directly instead of generating prose beyond fixed response messages. It cannot answer about client accounts, orders, unpublished work, or other information absent from published Projects.

## Routes

| Route | Behavior |
| --- | --- |
| `GET /assistant` | Show the public question form. |
| `POST /assistant` | Validate the question, search public Projects, and show matching project cards. |

This boundary is independent of authentication: visitors need not sign in, and private client or owner pages are not tools available to the assistant.
