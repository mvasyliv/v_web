from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from threading import Lock

from fastapi import HTTPException, Request

from v_web.web.security import PRIVATE_HEADERS

WINDOW = timedelta(minutes=15)
RECOVERY_LIMIT = 5
LOGIN_LIMIT = 10
ASSISTANT_LIMIT = 30


class RateLimiter:
    def __init__(self) -> None:
        self._attempts: dict[str, deque[datetime]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str, limit: int, now: datetime) -> bool:
        cutoff = now - WINDOW
        with self._lock:
            attempts = self._attempts[key]
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if len(attempts) >= limit:
                return False
            attempts.append(now)
            return True


def ensure_app_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = request.app.state.rate_limiter = RateLimiter()
    return limiter


def _client_address(request: Request) -> str:
    client = request.scope.get("client")
    if isinstance(client, tuple) and client:
        host = client[0]
        return str(host) if isinstance(host, str) else "unknown"
    if isinstance(client, list) and client:
        host = client[0]
        return str(host) if isinstance(host, str) else "unknown"
    return "unknown"


async def require_rate_limit(request: Request) -> None:
    if request.method != "POST":
        return
    path = request.url.path
    if path == "/login":
        limit = LOGIN_LIMIT
        bucket = "login"
    elif path in {"/password-recovery", "/password-recovery/reset"}:
        limit = RECOVERY_LIMIT
        bucket = "recovery"
    elif path == "/assistant":
        limit = ASSISTANT_LIMIT
        bucket = "assistant"
    else:
        return
    address = _client_address(request)
    limiter = ensure_app_limiter(request)
    if not limiter.check(f"{bucket}:{address}", limit, datetime.now(UTC)):
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Try again later.",
            headers=PRIVATE_HEADERS,
        )
