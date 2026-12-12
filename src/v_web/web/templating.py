from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from v_web.web.csrf import attach_form_cookie, form_token

PACKAGE_DIRECTORY = Path(__file__).resolve().parent.parent
TEMPLATES_DIRECTORY = PACKAGE_DIRECTORY / "templates"
STATIC_DIRECTORY = PACKAGE_DIRECTORY / "static"

# Jinja2 escapes HTML templates by default; keep it that way.
templates = Jinja2Templates(directory=TEMPLATES_DIRECTORY)
templates.env.globals["csrf_for"] = form_token


def render(
    request: Request, name: str, context: dict[str, Any] | None = None, *, status_code: int = 200
) -> HTMLResponse:
    response = templates.TemplateResponse(request, name, context or {}, status_code=status_code)
    attach_form_cookie(request, response)
    return response
