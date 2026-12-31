from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Path, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import OperationalError

from app import services, training
from app.config import STATIC_DIR
from app.database import run_in_transaction, run_snapshot
from app.errors import DomainError

SELF = "http://127.0.0.1:8088"
Id = Annotated[int, Path(ge=1, le=2**31 - 1)]
Key = Annotated[int, Field(ge=1, le=2**31 - 1)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConnectIn(Payload):
    url: str = Field(min_length=3, max_length=300)
    key: str = Field(min_length=1, max_length=500)


class Line(Payload):
    offer_id: Key
    share: int = Field(ge=0, le=100)
    active: bool


class SaveIn(Payload):
    base: list[Line] = Field(max_length=1000)
    lines: list[Line] = Field(min_length=1, max_length=1000)


class CreateIn(Payload):
    name: str = Field(min_length=1, max_length=200)
    flow: str = Field(min_length=1, max_length=200)
    geo: list[Annotated[str, Field(pattern=r"^[A-Z]{2}$")]] = Field(default=[], max_length=250)
    offer_id: Key
    elsewhere: str = Field(default="", max_length=2000, pattern=r"^(https?://\S+)?$")
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_in_transaction(services.init_database)
    with httpx.Client(timeout=httpx.Timeout(30, connect=8)) as http:
        app.state.http, app.state.base = http, SELF
        yield


app = FastAPI(title="Campaign Editor", description="Редактор кампаний и офферов для Keitaro", version="1.0.0", lifespan=lifespan)
app.include_router(training.router)

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _is_foreign_origin(request: Request) -> bool:
    source = request.headers.get("origin") or request.headers.get("referer")
    if source is None:
        return False  # не браузер
    try:
        return urlsplit(source).netloc.lower() != request.headers.get("host", "").lower()
    except ValueError:
        return True


@app.middleware("http")
async def security_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.method not in ("GET", "HEAD", "OPTIONS") and _is_foreign_origin(request):
        response: Response = JSONResponse({"detail": "Запрос с чужого сайта отклонён.", "code": "foreign_origin"}, status_code=403)
    else:
        response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith(("/docs", "/redoc")):
        response.headers["Content-Security-Policy"] = CSP
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
    return response


@app.exception_handler(DomainError)
def handle_domain_error(_: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(jsonable_encoder(exc.as_dict()), status_code=exc.status)


@app.exception_handler(OperationalError)
def handle_database_down(_: Request, __: OperationalError) -> JSONResponse:
    return JSONResponse({"detail": "База данных недоступна или занята. Повторите попытку.", "code": "database_unavailable"}, status_code=503)


@app.exception_handler(RequestValidationError)
def handle_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Само значение в ответ не кладём: среди полей есть ключ трекера.
    where = {"key": "ключ", "url": "адрес", "name": "название", "geo": "страны", "elsewhere": "ссылка"}.get(str(exc.errors()[0]["loc"][-1]), "запрос")
    return JSONResponse({"detail": f"Неверное значение: {where}.", "code": "validation"}, status_code=422)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "CampaignEditor"}


@app.get("/api/connection")
def connection() -> dict[str, Any] | None:
    return run_snapshot(services.connection)


@app.put("/api/connection", status_code=204)
def connect(body: ConnectIn, request: Request) -> None:
    services.connect(request.app.state.http, body.url, body.key)


@app.put("/api/connection/training", status_code=204)
def connect_training(request: Request) -> None:
    services.connect_training(request.app.state.base)


@app.delete("/api/connection", status_code=204)
def disconnect() -> None:
    run_in_transaction(services.disconnect)


@app.get("/api/campaigns")
def campaigns(request: Request) -> dict[str, Any]:
    client, _ = services.open_client(request.app.state.http)
    return {"campaigns": services.campaigns(client), "offers": services.offers(client)}


@app.post("/api/campaigns", status_code=201)
def create(body: CreateIn, request: Request) -> dict[str, int]:
    geo = list(dict.fromkeys(body.geo))
    return {"id": services.create(request.app.state.http, body.name, body.flow, geo, body.offer_id, body.elsewhere, body.request_id)}


@app.get("/api/campaigns/{campaign_id}")
def campaign(campaign_id: Id, request: Request) -> dict[str, Any]:
    client, _ = services.open_client(request.app.state.http)
    return {"flows": services.flows(client, campaign_id), "history": run_snapshot(lambda s: services.history(s, campaign_id))}


@app.put("/api/flows/{flow_id}/offers")
def save(flow_id: Id, body: SaveIn, request: Request) -> dict[str, Any]:
    dump = lambda lines: [x.model_dump() for x in lines]  # noqa: E731
    return services.save(request.app.state.http, flow_id, dump(body.base), dump(body.lines))


@app.post("/api/changes/{change_id}/undo")
def undo(change_id: Id, request: Request) -> dict[str, Any]:
    return services.undo(request.app.state.http, change_id)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
