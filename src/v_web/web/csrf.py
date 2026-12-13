import hmac
from collections.abc import AsyncIterator

from fastapi import HTTPException, Request, Response

from v_web.tokens import generate_token, is_well_formed_token
from v_web.web.security import PRIVATE_HEADERS
# web session
SESSION_COOKIE = "v_web_session"


def _cookie_name(request: Request) -> str:
    if request.app.state.settings.allow_local_http_cookie:
        return "v_web_local_csrf"
    return "__Host-v_web_csrf"


def _proof(request: Request, seed: str, method: str, path: str) -> str:
    session = request.cookies.get(SESSION_COOKIE)
    binding = session if is_well_formed_token(session) else "anonymous"
    message = f"csrf:v1:{binding}:{method}:{path}".encode()
    return hmac.digest(seed.encode("ascii"), message, "sha256").hex()


def form_token(request: Request, path: str, method: str = "POST") -> str:
    seed = request.cookies.get(_cookie_name(request))
    if not is_well_formed_token(seed):
        seed = getattr(request.state, "new_csrf_seed", None)
        if seed is None:
            seed = request.state.new_csrf_seed = generate_token()
    return _proof(request, seed, method, path)


def attach_form_cookie(request: Request, response: Response) -> None:
    seed = getattr(request.state, "new_csrf_seed", None)
    if seed is not None:
        response.set_cookie(
            _cookie_name(request), seed, httponly=True,
            secure=not request.app.state.settings.allow_local_http_cookie, samesite="lax", path="/",
        )


def clear_form_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        _cookie_name(request), httponly=True,
        secure=not request.app.state.settings.allow_local_http_cookie, samesite="lax", path="/",
    )


async def require_csrf(request: Request) -> AsyncIterator[None]:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        yield
        return

    seed = request.cookies.get(_cookie_name(request))
    failure = HTTPException(403, "Invalid form token. Reload the page.", headers=PRIVATE_HEADERS)
    if not is_well_formed_token(seed):
        raise failure
    expected = _proof(request, seed, request.method, request.url.path)
    headers = request.headers.getlist("x-csrf-token")
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type in {"application/x-www-form-urlencoded", "multipart/form-data"}:
        async with request.form() as form:
            proofs = [*headers, *form.getlist("csrf_token")]
            if not _matches(proofs, expected):
                raise failure
            yield
    else:
        if not _matches(headers, expected):
            raise failure
        yield


def _matches(values: list, expected: str) -> bool:
    return (len(values) == 1 and isinstance(values[0], str) and values[0].isascii()
            and hmac.compare_digest(values[0], expected))
