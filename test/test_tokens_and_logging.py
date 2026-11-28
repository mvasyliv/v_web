import logging
import re

import pytest

from v_web.logging_filters import TokenRedactionFilter, install_token_redaction
from v_web.tokens import digest_token, generate_token, is_well_formed_token


def test_tokens_are_random_and_well_formed() -> None:
    tokens = {generate_token() for _ in range(50)}

    assert len(tokens) == 50
    assert all(is_well_formed_token(token) for token in tokens)
    assert all(len(token) == 43 for token in tokens)


def test_digest_is_a_lowercase_sha256_hex_string() -> None:
    digest = digest_token("A" * 43)

    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest != "A" * 43
    assert digest == digest_token("A" * 43)


@pytest.mark.parametrize(
    "value", [None, 5, "", "A" * 42, "A" * 44, "A" * 42 + "!", "A" * 42 + "\n", "é" * 43]
)
def test_malformed_tokens_are_rejected(value: object) -> None:
    assert not is_well_formed_token(value)


def _access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1234", "GET", path, "1.1", 200),
        None,
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/register/verify?token=abc_DEF-123", "/register/verify?token=[redacted]"),
        ("/register/verify?a=1&token=abc&b=2", "/register/verify?a=1&token=[redacted]&b=2"),
        ("/register", "/register"),
    ],
)
def test_access_log_hides_token_values(path: str, expected: str) -> None:
    record = _access_record(path)

    assert TokenRedactionFilter().filter(record) is True
    assert record.getMessage() == f'127.0.0.1:1234 - "GET {expected} HTTP/1.1" 200'


def test_filter_installs_once() -> None:
    logger = logging.getLogger("uvicorn.access")
    before = len(logger.filters)

    install_token_redaction()
    install_token_redaction()

    assert len(logger.filters) - before <= 1
    assert sum(isinstance(item, TokenRedactionFilter) for item in logger.filters) == 1
