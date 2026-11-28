from email_validator import EmailNotValidError, validate_email


class InvalidEmailError(ValueError):
    """Raised when a value is not an acceptable email address."""


def normalize_email(value: str) -> str:
    """Return the canonical form of an email address.

    This is the single normalization function required by the email policy for
    registration, owner-created clients, login lookup, invitations, recovery,
    and email changes. The validator also enforces the RFC length limits of
    254 characters in total and 64 characters before the @-sign.
    """
    if not isinstance(value, str):
        raise TypeError(f"Expected a string, got {type(value).__name__}.")
    try:
        result = validate_email(
            value.strip(),
            check_deliverability=False,
            allow_smtputf8=False,
            allow_quoted_local=False,
            allow_domain_literal=False,
            allow_display_name=False,
            strict=True,
        )
    except EmailNotValidError as error:
        raise InvalidEmailError(str(error)) from error
    # The validator returns internationalized domains in Unicode form; the
    # whole address is then lowercased so case-only variants compare equal.
    return result.normalized.lower()
