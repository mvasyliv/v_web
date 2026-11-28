import logging
import re

_TOKEN_QUERY = re.compile(r"([?&]token=)[^&\s\"]*")
_ACCESS_LOGGER = "uvicorn.access"


class TokenRedactionFilter(logging.Filter):
    """Hide single-use token values in logged request lines.

    The access log records the full request target, which for verification
    links contains the raw token.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact(argument) for argument in record.args)
        return True


def _redact(value: object) -> object:
    if isinstance(value, str):
        return _TOKEN_QUERY.sub(r"\1[redacted]", value)
    return value


def install_token_redaction() -> None:
    logger = logging.getLogger(_ACCESS_LOGGER)
    if not any(isinstance(item, TokenRedactionFilter) for item in logger.filters):
        logger.addFilter(TokenRedactionFilter())
