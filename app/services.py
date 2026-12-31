"""Правила редактора. Главное из них: ничего не записать вслепую поверх чужих изменений."""

from __future__ import annotations

import secrets
import threading
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app import secret, training
from app.countries import COUNTRIES
from app.database import run_in_transaction, run_snapshot
from app.errors import DomainError, not_found
from app.keitaro import Client, Unknown, clean_url
from app.models import Change, Connection
from app.schema import ensure_schema

INIT_LOCK = 720_660
HISTORY = 50
WITH_OFFERS = ("landings", "offers")
_locks: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)  # на поток одна запись за раз

Lines = list[dict[str, Any]]


def init_database(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": INIT_LOCK})
    ensure_schema(session.connection())


# ---------------------------------------------------------------- подключение


def connection(session: Session) -> dict[str, Any] | None:
    c = session.get(Connection, 1)
    return c and {"url": c.url, "key_tail": c.key_tail, "training": c.training, "plain": c.url.startswith("http://") and not c.training}


def connect(http: httpx.Client, url: str, key: str) -> None:
    """Сначала проверяем ключ настоящим запросом и только потом запоминаем."""
    url, key = clean_url(url), "".join(key.split())
    if not key.isascii() or not key:
        raise DomainError("В ключе только латинские буквы и цифры. Скопируйте его ещё раз.", status=422, code="bad_key")
    Client(http, url, key).check()
    _remember(url, key, key[-4:], False)


def connect_training(base: str) -> None:
    run_in_transaction(training.reset)
    _remember(f"{base}/training-keitaro", training.KEY, "", True)


def _remember(url: str, key: str, tail: str, is_training: bool) -> None:
    def work(session: Session) -> None:
        session.execute(delete(Connection))
        session.add(Connection(id=1, url=url, key=secret.lock(key), key_tail=tail, training=is_training))
        if is_training:
            session.execute(delete(Change).where(Change.tracker == url))

    run_in_transaction(work)


def disconnect(session: Session) -> None:
    session.execute(delete(Connection))


def open_client(http: httpx.Client) -> tuple[Client, str]:
    found = run_snapshot(lambda s: (c.url, c.key) if (c := s.get(Connection, 1)) else None)
    if found is None:
        raise DomainError("Сначала подключите Keitaro.", code="not_connected")
    return Client(http, found[0], secret.unlock(found[1])), found[0]


# ---------------------------------------------------------------- чтение


def campaigns(client: Client) -> list[dict[str, Any]]:
    rows = [c for c in client.campaigns() if c.get("state") != "deleted"]
    return [{"id": int(c["id"]), "name": str(c.get("name") or f"Кампания {c['id']}"), "active": c.get("state") == "active"} for c in rows]


def offers(client: Client) -> list[dict[str, Any]]:
    return [
        {"id": int(o["id"]), "name": str(o.get("name") or f"Оффер {o['id']}"), "active": o.get("state") == "active", "geo": _words(o.get("country"))}
        for o in client.offers()
        if o.get("state") != "deleted"
    ]


def _words(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.replace(";", ",").split(",")
    return [str(x).strip().upper() for x in value if str(x).strip()] if isinstance(value, list) else []


def flows(client: Client, campaign_id: int) -> list[dict[str, Any]]:
    rows = [f for f in client.flows(campaign_id) if f.get("state") != "deleted"]
    order = {"forced": 0, "regular": 1, "default": 2}
    rows.sort(key=lambda f: (order.get(f.get("type"), 1), int(f.get("position") or 0), int(f["id"])))
    return [_flow(f) for f in rows]


def _flow(f: dict[str, Any]) -> dict[str, Any]:
    geo = [
        {"accept": x.get("mode") != "reject", "codes": _words(x.get("payload"))}
        for x in f.get("filters") or [] if isinstance(x, dict) and x.get("name") == "country"
    ]  # fmt: skip
    return {
        "id": int(f["id"]), "name": str(f.get("name") or f"Поток {f['id']}"), "type": f.get("type"), "active": f.get("state") == "active",
        "editable": f.get("schema") in WITH_OFFERS, "geo": geo, "other_filters": len(f.get("filters") or []) - len(geo),
        "target": f["action_payload"] if isinstance(f.get("action_payload"), str) else "", "offers": lines_of(f),
    }  # fmt: skip


def lines_of(f: dict[str, Any]) -> Lines:
    return [
        {"offer_id": int(o["offer_id"]), "share": int(float(o.get("share") or 0)), "active": o.get("state", "active") == "active"}
        for o in f.get("offers") or []
        if o.get("state") != "deleted"
    ]


def _same(a: Lines, b: Lines) -> bool:
    key = lambda x: (x["offer_id"], x["share"], x["active"])  # noqa: E731
    return sorted(map(key, a)) == sorted(map(key, b))


# ---------------------------------------------------------------- запись


def _check_lines(lines: Lines) -> None:
    ids = [x["offer_id"] for x in lines]
    if len(ids) != len(set(ids)):
        raise DomainError("Один оффер указан дважды.", status=422, code="twice")
    active = [x for x in lines if x["active"]]
    if not active:
        raise DomainError("В потоке должен остаться хотя бы один активный оффер.", status=422, code="no_active")
    total = sum(x["share"] for x in active)
    if total != 100:
        raise DomainError(f"Сумма долей {total} %, а должна быть 100 %.", status=422, code="bad_sum")
    if any(x["share"] for x in lines if not x["active"]):
        raise DomainError("У выключенного оффера доля должна быть 0.", status=422, code="bad_sum")


def save(http: httpx.Client, flow_id: int, base: Lines, lines: Lines, *, kind: str = "save") -> dict[str, Any]:
    """base: что человек видел, когда начал править. Если в Keitaro уже не так, не пишем, а показываем разницу."""
    _check_lines(lines)
    client, tracker = open_client(http)
    with _locks[flow_id]:
        current = client.flow(flow_id)
        if current.get("schema") not in WITH_OFFERS:
            raise DomainError("В этом потоке офферов нет, он ведёт на ссылку.", status=422, code="no_offers")
        before = lines_of(current)
        if not _same(before, base):
            raise DomainError("Пока вы правили, поток изменили в Keitaro. Ничего не записано.", code="changed", flow=_flow(current))
        added = {x["offer_id"] for x in lines} - {x["offer_id"] for x in before}
        if added and (lost := added - {o["id"] for o in offers(client)}):
            raise DomainError(f"Оффера с ID {min(lost)} в Keitaro нет.", status=422, code="no_offer")
        if _same(before, lines):
            return {"flow": _flow(current), "changed": False}
        wanted = [{"offer_id": x["offer_id"], "share": x["share"], "state": "active" if x["active"] else "disabled"} for x in lines]
        unclear = None
        try:
            client.set_offers(flow_id, wanted)
        except Unknown as exc:
            unclear = exc
        # Верим не ответу на запись, а тому, что в потоке теперь на самом деле.
        try:
            now = client.flow(flow_id)
        except DomainError as exc:
            raise DomainError("Изменение отправлено, но проверить его не получилось. Обновите кампанию и посмотрите, что записалось.", status=502, code="unchecked") from exc
        after = lines_of(now)
        if _same(after, before):
            raise unclear or DomainError("Keitaro принял запрос, но ничего не изменил. Проверьте права ключа.", status=502, code="ignored")
        _write_down(Change(
            tracker=tracker, kind=kind, campaign_id=int(now.get("campaign_id") or 0), flow_id=flow_id,
            flow_name=str(now.get("name") or "")[:300], before=before, after=after,
        ))  # fmt: skip
    if not _same(after, lines):
        raise DomainError("Keitaro записал не совсем то, что просили. Посмотрите, что получилось.", status=502, code="differs", flow=_flow(now))
    return {"flow": _flow(now), "changed": True}


def _write_down(change: Change) -> None:
    run_in_transaction(lambda s: s.add(change))


def history(session: Session, campaign_id: int) -> list[dict[str, Any]]:
    c = session.get(Connection, 1)
    rows = session.scalars(
        select(Change).where(Change.tracker == (c.url if c else ""), Change.campaign_id == campaign_id).order_by(Change.id.desc()).limit(HISTORY)
    )
    return [{"id": x.id, "at": x.at, "kind": x.kind, "flow_id": x.flow_id, "flow_name": x.flow_name, "before": x.before, "after": x.after} for x in rows]


def undo(http: httpx.Client, change_id: int) -> dict[str, Any]:
    """Вернуть можно, пока поток такой, каким его оставило это изменение."""
    _, tracker = open_client(http)
    change = run_snapshot(lambda s: s.get(Change, change_id))
    if change is None or change.tracker != tracker or change.kind == "create" or change.flow_id is None:
        raise not_found("Это изменение вернуть нельзя.")
    return save(http, change.flow_id, change.after, change.before, kind="undo")


# ---------------------------------------------------------------- новая кампания


def create(http: httpx.Client, name: str, flow: str, geo: list[str], offer_id: int, elsewhere: str, request_id: str) -> int:
    """Кампания создаётся выключенной и включается последним шагом: пустая она трафик не примет."""
    unknown = [code for code in geo if code not in COUNTRIES]
    if unknown:
        hint = " Великобритания это GB." if "UK" in unknown else ""
        raise DomainError(f"Нет такой страны: {', '.join(unknown)}.{hint}", status=422, code="bad_geo")
    if elsewhere and not geo:
        raise DomainError("Ссылка для остальных стран нужна, только если указаны страны.", status=422, code="no_geo")
    client, tracker = open_client(http)
    with _locks[0]:
        done = run_snapshot(lambda s: s.scalar(select(Change.campaign_id).where(Change.request_id == request_id)))
        if done:
            return done  # повторный щелчок
        if offer_id not in {o["id"] for o in offers(client)}:
            raise DomainError("Такого оффера в Keitaro нет.", status=422, code="no_offer")
        try:
            made = client.create_campaign({"name": name, "alias": secrets.token_hex(4), "type": "position", "state": "disabled"})
        except Unknown as exc:
            raise DomainError(
                "Keitaro не ответил. Кампания могла создаться выключенной: обновите список, прежде чем пробовать снова.", status=502, code="unknown_result"
            ) from exc
        campaign_id = int(made["id"])
        lines = [{"offer_id": offer_id, "share": 100, "active": True}]
        _write_down(Change(
            tracker=tracker, kind="create", campaign_id=campaign_id, flow_id=None, flow_name=flow, before=[], after=lines, request_id=request_id,
        ))  # fmt: skip
        common = {"campaign_id": campaign_id, "state": "active", "action_type": "http", "collect_clicks": True}
        try:
            client.create_flow(common | {
                "name": flow, "type": "regular", "schema": "landings", "position": 1,
                "filters": [{"name": "country", "mode": "accept", "payload": geo}] if geo else [],
                "offers": [{"offer_id": offer_id, "share": 100, "state": "active"}],
            })  # fmt: skip
            if elsewhere:
                client.create_flow(common | {"name": "Остальные страны", "type": "default", "schema": "redirect", "position": 2, "action_payload": elsewhere})
            client.update_campaign(campaign_id, {"state": "active"})
        except DomainError as exc:
            raise DomainError(
                f"Кампания №{campaign_id} создана, но не закончена и осталась выключенной. {exc.message} Доделайте или удалите её в Keitaro.",
                status=502, code="half", campaign_id=campaign_id,
            ) from exc  # fmt: skip
    return campaign_id

