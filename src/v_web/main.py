from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.staticfiles import StaticFiles

from v_web.database import create_database_engine, get_database_path
from v_web.logging_filters import install_token_redaction
from v_web.mail import EmailSender, build_email_sender
from v_web.settings import Settings, load_settings
from v_web.web.account_access import router as account_access_router
from v_web.web.assistant import router as assistant_router
from v_web.web.client_profile import router as client_profile_router
from v_web.web.csrf import require_csrf
from v_web.web.invitation import router as invitation_router
from v_web.web.orders import router as orders_router
from v_web.web.owner_orders import router as owner_orders_router
from v_web.web.password_recovery import router as password_recovery_router
from v_web.web.projects import router as projects_router
from v_web.web.owner_projects import router as owner_projects_router
from v_web.web.rate_limit import require_rate_limit
from v_web.web.registration import router as registration_router
from v_web.web.security import request_validation_error_handler
from v_web.web.sessions import router as session_router
from v_web.web.templating import STATIC_DIRECTORY


def read_root() -> dict[str, str]:
    return {"message": "Welcome to v_web!"}


def create_app(
    *, settings: Settings | None = None, email_sender: EmailSender | None = None
) -> FastAPI:
    """Create the application.

    Settings come from the environment and the sender from the settings unless
    explicit objects are given, which tests use to avoid real email delivery.
    """

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        resolved_settings = load_settings() if settings is None else settings
        sender = (
            build_email_sender(resolved_settings)
            if email_sender is None
            else email_sender
        )
        install_token_redaction()
        engine = create_database_engine(get_database_path())
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            fastapi_app.state.database_engine = engine
            fastapi_app.state.settings = resolved_settings
            fastapi_app.state.email_sender = sender
            yield
        finally:
            fastapi_app.state.database_engine = None
            fastapi_app.state.settings = None
            fastapi_app.state.email_sender = None
            engine.dispose()

    application = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(require_csrf), Depends(require_rate_limit)],
    )
    application.add_exception_handler(
        RequestValidationError, request_validation_error_handler
    )
    application.mount(
        "/static", StaticFiles(directory=STATIC_DIRECTORY), name="static"
    )
    application.add_api_route("/", read_root, methods=["GET"])
    application.include_router(registration_router)
    application.include_router(invitation_router)
    application.include_router(session_router)
    application.include_router(account_access_router)
    application.include_router(client_profile_router)
    application.include_router(orders_router)
    application.include_router(owner_orders_router)
    application.include_router(password_recovery_router)
    application.include_router(projects_router)
    application.include_router(assistant_router)
    application.include_router(owner_projects_router)
    return application


app = create_app()
