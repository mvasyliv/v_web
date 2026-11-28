from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from v_web.database import create_database_engine, get_database_path


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    engine = create_database_engine(get_database_path())
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        application.state.database_engine = engine
        yield
    finally:
        application.state.database_engine = None
        engine.dispose()


def read_root() -> dict[str, str]:
    return {"message": "Welcome to v_web!"}


def create_app() -> FastAPI:
    application = FastAPI(lifespan=lifespan)
    application.add_api_route("/", read_root, methods=["GET"])
    return application


app = create_app()
