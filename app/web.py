from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .browser import PlaywrightGateway
from .config import Settings, load_config
from .db import Database
from .errors import AppError, NotFoundError
from .service import OrderService

logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent
STATUS_BY_CODE = {
    "not_found": 404,
    "validation_error": 422,
    "form_error": 422,
    "conflict": 409,
    "duplicate_warning": 409,
    "session_required": 409,
    "browser_busy": 409,
    "browser_error": 503,
    "automation_failed": 502,
    "app_error": 400,
}


class DraftBody(BaseModel):
    draft: dict[str, Any] = Field(default_factory=dict)


class SubmitBody(BaseModel):
    draft: dict[str, Any] | None = None
    confirm_duplicate: bool = False


class PasteBody(BaseModel):
    text: str = ""


class RejectBody(BaseModel):
    pass


def create_app(
    config_path: str | Path | None = None,
    *,
    settings: Settings | None = None,
    gateway: Any | None = None,
) -> FastAPI:
    settings = settings or load_config(config_path)
    db = Database(settings.db_file)
    owns_gateway = gateway is None
    gateway = gateway or PlaywrightGateway(settings)
    service = OrderService(settings, db, gateway)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            if owns_gateway:
                gateway.close()

    app = FastAPI(title="Rivaf Order Desk", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.service = service
    app.state.gateway = gateway

    templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
    static_dir = APP_DIR / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        code = getattr(exc, "code", "app_error")
        status_code = STATUS_BY_CODE.get(code, 400)
        detail = dict(getattr(exc, "detail", {}) or {})
        return JSONResponse(
            status_code=status_code,
            content={
                "ok": False,
                "error": {"code": code, "message": getattr(exc, "message", str(exc)), "detail": detail},
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server error", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content={
                "ok": False,
                "error": {
                    "code": "server_error",
                    "message": "Unexpected server error. Check the terminal running the app for details.",
                    "detail": {"type": exc.__class__.__name__},
                },
            },
        )

    @app.get("/")
    def index(request: Request):
        return templates.TemplateResponse(request=request, name="index.html", context={})

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        return service.bootstrap()

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return {"ok": True, "status": service.status()}

    @app.post("/api/session/open")
    def session_open() -> dict[str, Any]:
        result = service.open_login()
        return {"ok": True, "session": result, "status": service.status()}

    @app.post("/api/session/check")
    def session_check() -> dict[str, Any]:
        return {"ok": True, "status": service.check_sessions()}

    @app.post("/api/shipping/inspect")
    def shipping_inspect() -> dict[str, Any]:
        inspection = service.inspect_shipping()
        return {"ok": True, "inspection": inspection, "status": service.status()}

    @app.post("/api/whatsapp/fetch")
    def whatsapp_fetch() -> dict[str, Any]:
        messages = service.fetch_messages()
        return {"ok": True, "messages": messages, "status": service.status()}

    @app.post("/api/messages/paste")
    def message_paste(payload: PasteBody = Body(...)) -> dict[str, Any]:
        order = service.paste_message(payload.text)
        return {"ok": True, "order": order, "messages": service.list_messages(), "orders": service.list_orders()}

    @app.post("/api/messages/{message_id}/parse")
    def message_parse(message_id: int) -> dict[str, Any]:
        order = service.parse_message(message_id)
        return {"ok": True, "order": order, "messages": service.list_messages(), "orders": service.list_orders()}

    @app.get("/api/orders/{order_id}")
    def order_get(order_id: int) -> dict[str, Any]:
        return {"ok": True, "order": service.get_order_detail(order_id)}

    @app.put("/api/orders/{order_id}")
    def order_update(order_id: int, payload: DraftBody = Body(...)) -> dict[str, Any]:
        order = service.update_draft(order_id, payload.draft)
        return {"ok": True, "order": order, "orders": service.list_orders()}

    @app.post("/api/orders/{order_id}/fill")
    def order_fill(order_id: int, payload: DraftBody = Body(...)) -> dict[str, Any]:
        outcome = service.fill_only(order_id, payload.draft)
        return {**outcome, "orders": service.list_orders()}

    @app.post("/api/orders/{order_id}/submit")
    def order_submit(order_id: int, payload: SubmitBody = Body(...)) -> dict[str, Any]:
        outcome = service.submit_order(
            order_id,
            payload.draft,
            confirm_duplicate=payload.confirm_duplicate,
        )
        return {**outcome, "orders": service.list_orders()}

    @app.post("/api/orders/{order_id}/reject")
    def order_reject(order_id: int) -> dict[str, Any]:
        order = service.reject_order(order_id)
        return {"ok": True, "order": order, "orders": service.list_orders()}

    @app.get("/api/artifacts/{filename}")
    def artifact(filename: str) -> FileResponse:
        if Path(filename).name != filename or filename in {"", ".", ".."}:
            raise NotFoundError("Artifact not found.")
        base = settings.artifacts_path.resolve()
        target = (base / filename).resolve()
        if base not in target.parents or not target.is_file():
            raise NotFoundError("Artifact not found.")
        return FileResponse(target)

    return app
