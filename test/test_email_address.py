import pytest

from v_web.email_address import InvalidEmailError, normalize_email

LOCAL_64 = "a" * 64
DOMAIN_189 = "a" * 63 + "." + "b" * 63 + "." + "c" * 57 + ".com"
DOMAIN_190 = "a" * 63 + "." + "b" * 63 + "." + "c" * 58 + ".com"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" Alice@Example.COM ", "alice@example.com"),
        ("\talice@example.com\n", "alice@example.com"),
        ("ALICE@EXAMPLE.COM", "alice@example.com"),
        ("first.last+Work@Example.com", "first.last+work@example.com"),
        ("user@Bücher.DE", "user@bücher.de"),
        ("user@xn--bcher-kva.de", "user@bücher.de"),
    ],
)
def test_normalize_email(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "alice@example.com",
        " Alice@Example.COM ",
        "first.last+tag@example.com",
        "user@xn--bcher-kva.de",
    ],
)
def test_normalization_is_idempotent(raw: str) -> None:
    canonical = normalize_email(raw)
    assert normalize_email(canonical) == canonical


def test_case_variants_share_one_canonical_address() -> None:
    assert normalize_email("alice@example.com") == normalize_email("ALICE@example.com")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("first.last@example.com", "firstlast@example.com"),
        ("alice+work@example.com", "alice@example.com"),
        ("alice@example.com", "alice@example.org"),
    ],
)
def test_distinct_addresses_stay_distinct(first: str, second: str) -> None:
    assert normalize_email(first) != normalize_email(second)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "alice",
        "alice @example.com",
        "alice@exam ple.com",
        "Alice <alice@example.com>",
        '"alice"@example.com',
        "alice@[127.0.0.1]",
        "alice@localhost",
        "alice@example",
        "alice@@example.com",
        "alice@example.com, bob@example.com",
        "алиса@example.com",
        f"{'a' * 65}@example.com",
        f"{LOCAL_64}@{DOMAIN_190}",
    ],
)
def test_invalid_addresses_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidEmailError):
        normalize_email(raw)


def test_length_limits() -> None:
    longest = f"{LOCAL_64}@{DOMAIN_189}"
    assert len(longest) == 254
    assert normalize_email(longest) == longest
    assert normalize_email(f"{LOCAL_64}@example.com").startswith(LOCAL_64)


def test_invalid_email_error_is_value_error() -> None:
    assert issubclass(InvalidEmailError, ValueError)


def test_non_string_input_is_rejected() -> None:
    with pytest.raises(TypeError):
        normalize_email(None)  # type: ignore[arg-type]
