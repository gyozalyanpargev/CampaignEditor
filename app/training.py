"""Учебный Keitaro: те же адреса и тот же вид ответов, но всё придумано. Для показа и для тестов."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import run_in_transaction
from app.models import Training

KEY = "training"
router = APIRouter(prefix="/training-keitaro/admin_api/v1", include_in_schema=False)

OFFERS = [
    (1, "Кофемашина Aroma", ["DE", "AT"]), (2, "Кофемашина Aroma, вторая страница", ["DE"]), (3, "Фитнес-браслет Pulse", ["PL", "CZ"]),
    (4, "Фитнес-браслет Pulse Pro", ["PL"]), (5, "Умная лампа Lumo", ["US", "CA"]), (6, "Умная лампа Lumo, скидка", ["US"]),
    (7, "Курс английского Speak", []), (8, "Курс английского Speak, пробный урок", []), (9, "Рюкзак City", ["GB"]), (10, "Набор ножей Chef", ["FR", "DE"]),
]  # fmt: skip


def _flow(flow_id: int, campaign: int, position: int, name: str, geo: list[str], offers: list[tuple[int, int]], **more: Any) -> dict[str, Any]:
    return {
        "id": flow_id, "campaign_id": campaign, "type": "regular", "name": name, "position": position, "weight": 0, "state": "active",
        "action_type": "http", "action_payload": "", "schema": "landings", "collect_clicks": True, "filter_or": False,
        "filters": [{"id": flow_id, "stream_id": flow_id, "name": "country", "mode": "accept", "payload": geo}] if geo else [],
        "triggers": [], "landings": [], "offers": [_line(flow_id, n, o, s) for n, (o, s) in enumerate(offers)],
    } | more  # fmt: skip


def _line(flow_id: int, number: int, offer: int, share: int, state: str = "active") -> dict[str, Any]:
    return {"id": flow_id * 100 + number, "stream_id": flow_id, "offer_id": offer, "share": share, "state": state}


def _start() -> dict[str, Any]:
    out = {"type": "default", "schema": "redirect", "action_payload": "https://example.com"}
    return {
        "next": 100,
        "campaigns": [
            {"id": i, "alias": f"demo{i}", "name": name, "type": "position", "state": state, "position": i}
            for i, name, state in [(1, "Кофемашины, Германия", "active"), (2, "Фитнес, Восточная Европа", "active"), (3, "Умный дом, США", "active"),
                                   (4, "Английский, весь мир", "active"), (5, "Рюкзаки, тест", "disabled")]
        ],
        "flows": [
            _flow(11, 1, 1, "Германия и Австрия", ["DE", "AT"], [(1, 70), (2, 30)]), _flow(12, 1, 2, "Остальные", [], [], **out),
            _flow(21, 2, 1, "Польша", ["PL"], [(3, 50), (4, 50)]), _flow(22, 2, 2, "Чехия", ["CZ"], [(3, 100)]), _flow(23, 2, 3, "Остальные", [], [], **out),
            _flow(31, 3, 1, "США и Канада", ["US", "CA"], [(5, 34), (6, 33), (10, 33)]),
            _flow(41, 4, 1, "Все страны", [], [(7, 60), (8, 40)]),
            _flow(51, 5, 1, "Великобритания", ["GB"], [(9, 100)]),
        ],
    }  # fmt: skip


def reset(session: Session) -> None:
    if row := session.get(Training, 1):
        row.data = _start()
    else:
        session.add(Training(id=1, data=_start()))


def _use(key: str | None, work: Any) -> Any:
    if key != KEY:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    def inside(session: Session) -> Any:
        row = session.get(Training, 1, with_for_update=True)
        if row is None:
            reset(session)
            session.flush()
            row = session.get(Training, 1)
        data = {k: (list(v) if isinstance(v, list) else v) for k, v in row.data.items()}
        answer = work(data)
        row.data = data
        return answer

    return run_in_transaction(inside)


Key = Annotated[str | None, Header(alias="Api-Key")]


def _bad(field: str, why: str) -> JSONResponse:
    return JSONResponse({field: [why]}, status_code=406)


def _find(data: dict[str, Any], what: str, item_id: int) -> tuple[int, dict[str, Any]] | None:
    return next(((n, dict(x)) for n, x in enumerate(data[what]) if x["id"] == item_id), None)


NOT_FOUND = {"error": "Entity not found"}


@router.get("/campaigns")
def campaigns(api_key: Key = None, limit: int = 100000, offset: int = 0) -> Any:
    return _use(api_key, lambda d: d["campaigns"][offset : offset + limit])


@router.post("/campaigns")
def create_campaign(body: dict[str, Any], api_key: Key = None) -> Any:
    def work(d: dict[str, Any]) -> Any:
        for field in ("alias", "name"):
            if not body.get(field):
                return _bad(field, "can not be blank")
        if any(c["alias"] == body["alias"] for c in d["campaigns"]):
            return _bad("alias", "already exists")
        d["next"] += 1
        d["campaigns"].append({"type": "position", "state": "active", **body, "id": d["next"]})
        return d["campaigns"][-1]

    return _use(api_key, work)


@router.put("/campaigns/{campaign_id}")
def update_campaign(campaign_id: int, body: dict[str, Any], api_key: Key = None) -> Any:
    def work(d: dict[str, Any]) -> Any:
        if not (found := _find(d, "campaigns", campaign_id)):
            return JSONResponse(NOT_FOUND, status_code=404)
        d["campaigns"][found[0]] = found[1] | body | {"id": campaign_id}
        return d["campaigns"][found[0]]

    return _use(api_key, work)


@router.get("/campaigns/{campaign_id}/streams")
def flows(campaign_id: int, api_key: Key = None) -> Any:
    def work(d: dict[str, Any]) -> Any:
        if not _find(d, "campaigns", campaign_id):
            return JSONResponse(NOT_FOUND, status_code=404)
        return [f for f in d["flows"] if f["campaign_id"] == campaign_id]

    return _use(api_key, work)


@router.get("/streams/{flow_id}")
def flow(flow_id: int, api_key: Key = None) -> Any:
    return _use(api_key, lambda d: found[1] if (found := _find(d, "flows", flow_id)) else JSONResponse(NOT_FOUND, status_code=404))


@router.post("/streams")
def create_flow(body: dict[str, Any], api_key: Key = None) -> Any:
    def work(d: dict[str, Any]) -> Any:
        for field in ("campaign_id", "schema", "type", "name", "action_type"):
            if not body.get(field):
                return _bad(field, "can not be blank")
        d["next"] += 1
        d["flows"].append(_save({"state": "active", "filters": [], "offers": [], "position": 1}, body, d["next"]))
        return d["flows"][-1]

    return _use(api_key, work)


@router.put("/streams/{flow_id}")
def update_flow(flow_id: int, body: dict[str, Any], api_key: Key = None) -> Any:
    def work(d: dict[str, Any]) -> Any:
        if not (found := _find(d, "flows", flow_id)):
            return JSONResponse(NOT_FOUND, status_code=404)
        d["flows"][found[0]] = _save(found[1], body, flow_id)
        return d["flows"][found[0]]

    return _use(api_key, work)


def _save(old: dict[str, Any], body: dict[str, Any], flow_id: int) -> dict[str, Any]:
    new = old | body | {"id": flow_id, "updated_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}"}
    if "offers" in body:
        new["offers"] = [_line(flow_id, n, o["offer_id"], o["share"], o.get("state", "active")) for n, o in enumerate(body["offers"])]
    return new


@router.get("/offers")
def offers(api_key: Key = None) -> Any:
    return _use(api_key, lambda _: [{"id": i, "name": name, "state": "active", "country": geo} for i, name, geo in OFFERS])
