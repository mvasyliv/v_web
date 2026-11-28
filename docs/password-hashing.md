# Password hashing

Agreed on 2026-11-28. This document fixes how passwords are checked and stored for the site owner and for clients. It is implemented in `v_web.passwords`; login and the registration, invitation, and recovery flows that call it are not implemented yet.

## Approved decisions

| Area | Decision |
| --- | --- |
| Library | [`argon2-cffi`](https://pypi.org/project/argon2-cffi/), declared as a direct dependency. No custom password cryptography. |
| Algorithm | Argon2id with the RFC 9106 low-memory profile: 64 MiB of memory, 3 passes, 4 lanes, a 16-byte random salt, and a 32-byte hash. The parameters are pinned in the module, so a library upgrade cannot change them silently. |
| Stored value | The PHC string (`$argon2id$v=19$m=65536,t=3,p=4$...`), which carries the salt and parameters. It goes in `identity.password_hash`. There is no separate salt column and no application-wide pepper. |
| Password rules | 15 to 128 characters with no composition rules, for the owner and for clients alike. Passwords are never trimmed. |
| Unicode | Passwords are normalized to NFKC before length checks, hashing, and verification, so visually equivalent spellings (for example `e` plus a combining accent versus `é`) match. Length is counted in code points after normalization. Lone surrogates, which cannot be stored as UTF-8, are rejected. |
| Breached-password check | Deferred; see [Still pending](#still-pending). |

## Functions

- `validate_password(password)` applies the rules and returns the normalized value. It raises `InvalidPasswordError`, a `ValueError` whose message never contains the password. The client schemas call it, so the schema and the hasher can never disagree about a valid password.
- `hash_password(password)` validates, then returns a salted Argon2id hash. Hashing is deliberately slow (about 0.1 s and 64 MiB per call), so call it outside database transactions.
- `verify_password(password, password_hash)` returns `True` or `False` and never raises for bad input. A password outside the rules, a missing hash, a malformed hash, and a hash of another algorithm (including Argon2i and Argon2d) all return `False`. A missing or unusable hash is still verified against a placeholder hash, so the response time does not reveal whether an account exists or has a password.
- `needs_rehash(password_hash)` reports a hash made with outdated parameters, or an unreadable one.

All functions accept a `str` or a Pydantic `SecretStr`.

## Rules for callers

- Use the same generic error for an unknown email, a missing password, and a wrong password.
- After a successful login, if `needs_rehash()` is true, store a fresh `hash_password()` of the submitted password.
- Never log, echo, or return a password or a hash, and never put them in a URL or a response schema.
- Verification is CPU- and memory-intensive. The login and recovery tasks must add rate limits before these endpoints are exposed.
- Changing the parameters, or the password rules, needs a documented decision: existing hashes keep working and are upgraded through `needs_rehash()`.

## Still pending

A check against lists of breached or commonly used passwords, which NIST SP 800-63B-4 recommends, is not implemented. The choice between a bundled offline list and an online range service such as Have I Been Pwned, which sends a hash prefix to a third party, is open. Decide it before public registration accepts real clients; until then only the length rules apply.
