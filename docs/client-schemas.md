# Client request and response schemas

Agreed on 2026-11-27. The schemas live in `v_web.schemas`; email normalization lives in `v_web.email_address`. `ClientRegistration` is used by the [registration endpoint](registration.md) and `ClientCreate` by the [owner-created client flow](client-invitations.md); no other endpoints use them yet.

## Schemas

| Schema | Used for | Fields |
| --- | --- | --- |
| `ClientRegistration` | Public self-registration | `name`, `email`, optional `phone` and `company`, and `password` |
| `ClientCreate` | Owner-created clients | `name`, `email`, optional `phone` and `company`; no password, because the client sets it through the invitation flow |
| `ClientUpdate` | Partial profile edits by the client or owner | Optional `name`, `phone`, and `company` |
| `ClientRead` | Client data returned to authorized readers | All [Client fields](client-fields.md): `id`, profile fields, both statuses, and the three UTC timestamps |
| `ClientPage` | Owner client-list response | `items` (`ClientRead` records), `total`, `page`, and `page_size` |

`ClientRegistration` and `ClientCreate` are separate classes that share a private base; neither is a subclass of the other.

- Request schemas reject unknown fields, including IDs, statuses, timestamps, roles, verification flags, and password hashes. The server assigns these values; lifecycle and status changes use dedicated operations.
- `ClientUpdate` does not accept `email`. Email changes require the separate verified email-change flow from the [email policy](client-email-policy.md). That flow remains unimplemented, but its successful-session effect is approved.
- `ClientRead` contains no credential, token, verification, or role fields and ignores such attributes on its source object. Do not return `ClientRead` from public self-registration; that endpoint must give the neutral acknowledgment required by the email policy.

The owner may list clients at `GET /owner/clients`, optionally filtering by `cooperation_status=active|ended` and using `page` (default `1`) and `page_size` (default `20`, maximum `100`). The response uses `ClientPage`, orders records by ID, and reports the total matching the filter. `GET /owner/clients/{client_id}` returns one `ClientRead`; authenticated clients use `GET /clients/me` for their own profile.

## Validation rules

| Field | Rule |
| --- | --- |
| `name` | Required. Leading and trailing whitespace is removed. Must be non-blank, at most 100 characters, and free of control characters. |
| `email` | Required. Normalized by `normalize_email()`, described below. |
| `phone` | Optional. Whitespace is trimmed and a blank value becomes `null`. At most 32 characters, containing at least one digit and only ASCII digits, spaces, and `+ ( ) - .`. No country-specific format is enforced. |
| `company` | Optional. Whitespace is trimmed and a blank value becomes `null`. At most 200 characters, free of control characters. |
| `password` | Registration only. 15 to 128 characters, counted as Unicode code points after NFKC normalization, with no composition rules, following NIST SP 800-63B-4. Lone surrogates are rejected. Passwords are never trimmed or altered by the schema and are stored in a `SecretStr`, so `repr()` and JSON output mask them. |

Lengths are counted after trimming. Inputs that are too long are rejected rather than truncated. Control characters include tabs and newlines; lone Unicode surrogates are rejected too.

The password is hashed with Argon2id after NFKC normalization, and the length limits are applied to the normalized value; see [password hashing](password-hashing.md). The breached-password check is still pending there.

## Email normalization

`normalize_email()` is the single shared normalization function required by the [email policy](client-email-policy.md). It uses `email-validator` without DNS or deliverability checks:

1. Remove leading and trailing whitespace.
2. Reject addresses with display names, quoted local parts, IP-address domains, domains without a dot, non-ASCII characters before the `@`, or internal whitespace.
3. Enforce the RFC length limits of 254 characters in total and 64 before the `@`.
4. Accept internationalized domains and store them in Unicode form; for example, `user@xn--bcher-kva.de` becomes `user@bücher.de`.
5. Lowercase the whole address.

Invalid addresses raise `InvalidEmailError`, a `ValueError` subclass that schemas report as validation errors.

## Usage

```python
client = Client.model_validate(create_request)
client = Client.model_validate(registration.model_dump(exclude={"password"}))
client.sqlmodel_update(update_request.model_dump(exclude_unset=True))
response = ClientRead.model_validate(client)
```

Use `exclude_unset=True` for updates so omitted fields stay unchanged, while an explicit `null` or blank `phone`/`company` clears the value. `name` cannot be cleared.

Enforce the canonical-email uniqueness through the database constraint and handle `IntegrityError` explicitly, because different inputs such as `ALICE@example.com` and `alice@example.com` collide after normalization.

## Error handling

Request schemas set `hide_input_in_errors`, so `str(ValidationError)` and tracebacks do not include submitted personal data or passwords. `ValidationError.errors()` still contains each rejected `input`, and FastAPI's default 422 response returns it. Endpoints and form handlers must not return or log raw `input` values; use `errors(include_input=False)` or render field messages only, especially for registration and other forms containing passwords.

## Checks

```bash
uv run --locked pytest -q test/test_email_address.py test/test_client_schemas.py
```
