# Owner account

Agreed on 2026-11-28. This document fixes how the single site-owner account is created. It is implemented in `v_web.owner` and the `v-web` command in `v_web.cli`. Owner login, password change, and recovery are not implemented yet.

## Approved decisions

| Area | Decision |
| --- | --- |
| Creation | Only by the `v-web create-owner` command, run on the server by someone with access to the application's database. There is no HTTP route, web form, request schema field, or startup hook that creates an owner. |
| Public registration | Creates client identities only. A role is never read from a request: the request schemas reject `role` and other server-managed fields. |
| Number of owners | Exactly one. The service refuses a second owner, and the `uq_identity_single_owner` index enforces it even if the service is bypassed. |
| Password input | A hidden prompt entered twice, or the first line of standard input with `--password-stdin`. The password is never accepted as a command-line argument or an environment variable. |
| Password rules | The same as for clients; see [password hashing](password-hashing.md). |
| Email verification | The owner's address is entered by the operator on the server, so `email_verified_at` is set at creation. |

## Usage

Create and migrate the database first. The command never creates a database file or applies migrations.

```bash
uv run --locked alembic upgrade head
uv run --locked v-web create-owner --email owner@example.com
```

For automation, pipe the password from a file that only the operator can read:

```bash
uv run --locked v-web create-owner --email owner@example.com --password-stdin < /secure/path/owner-password
```

Only the trailing line ending is removed, so spaces at either end belong to the password. The command prints the canonical email on success. On failure it prints a one-line error, makes no change, and exits with status 1. It never prints the password or its hash.

## What the command checks

1. The database file exists and has the authentication tables; otherwise it points to the migration command.
2. The email passes `normalize_email()` and the password passes the [password rules](password-hashing.md). The email is stored in canonical form.
3. No owner exists yet.
4. The email is not already used by a Client, because owner and Client emails must not overlap (see [Service responsibilities](auth-storage.md#service-responsibilities)). The reverse check is made by `v-web create-client` and `create_client_by_owner` ([client invitations](client-invitations.md#creation)); email change still has to do it.

The owner identity has no Client record, `session_version` 1, and an Argon2id password hash.

## Not covered

- Owner login, logout, and sessions: separate tasks under [TASKS.md](../TASKS.md).
- Changing or recovering the owner password, and replacing the owner. No supported command exists yet; a lost owner password needs a product decision before launch.
- Protecting the operator shell and the database file. Anyone who can run the command or edit the database can create or alter the owner.
