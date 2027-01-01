"""
FastAPI Application factory, lifecycle hooks, and router mounting.
"""
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.router import api_router
from backend.config import get_settings
from backend.core.errors import register_error_handlers
from backend.core.middleware import register_middleware
from backend.db.session import SessionLocal
from backend.logging import configure_logging, logger
from backend.services import executor_queue


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.environment)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info("app_startup", environment=settings.environment)
        stop = threading.Event()
        executor_queue.start_sync_loop(SessionLocal, stop)
        yield
        stop.set()
        logger.info("app_shutdown")

    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    register_middleware(app, settings)
    register_error_handlers(app)
    app.include_router(api_router)
    return app


app = create_app()
