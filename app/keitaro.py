"""Разговор с Keitaro. Адреса и поля по официальной схеме admin-api.docs.keitaro.io/openapi.json."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.errors import DomainError

PAGE = 1000
MAX_PAGES = 100


class Unknown(DomainError):
    """Запрос ушёл, а ответа нет. Мог и выполниться, поэтому результат надо перечитать."""


def clean_url(text: str) -> str:
    """Адрес, скопированный из браузера, со всеми /admin/... на конце, превращается в адрес трекера."""
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        parts, port = urlsplit(""), None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise DomainError("Адрес трекера должен быть вида https://tracker.example.com", status=422, code="bad_url")
    path = re.split(r"/(?:admin_api|admin)(?=/|$)", parts.path)[0].rstrip("/")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


class Client:
    def __init__(self, http: httpx.Client, url: str, key: str) -> None:
        self._http, self._base, self._key = http, f"{url}/admin_api/v1", key

    def _call(self, method: str, path: str, **more: Any) -> Any:
        writing = method != "GET"
        try:
            # Перенаправления не выполняем: ключ не должен уйти на чужой адрес.
            answer = self._http.request(method, self._base + path, headers={"Api-Key": self._key}, follow_redirects=False, **more)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise DomainError("Трекер не отвечает. Проверьте адрес и интернет.", status=502, code="tracker_off") from exc
        except httpx.HTTPError as exc:
            if writing:
                raise Unknown("Keitaro не ответил вовремя.", status=502, code="unknown_result") from exc
            raise DomainError("Трекер не ответил вовремя. Повторите.", status=502, code="tracker_slow") from exc
        code = answer.status_code
        try:
            body = answer.json()
        except ValueError:
            body = None
        if code == 401:
            raise DomainError("Keitaro не принял ключ. Нужен API-ключ, логин и пароль от админки не подходят.", status=422, code="bad_key")
        if code == 402:
            raise DomainError("Keitaro отвечает, что его лицензия не оплачена или не разрешает API.", status=502, code="license")
        if code == 403:
            raise DomainError("У этого ключа нет прав на такое действие.", status=502, code="no_rights")
        # Об ошибке Keitaro говорит и кодом, и телом {"error": ...}, иногда вместе с кодом 200.
        if code >= 400 or (isinstance(body, dict) and "error" in body and "id" not in body):
            if writing and code >= 500:
                raise Unknown(f"Keitaro ответил ошибкой {code}.", status=502, code="unknown_result")
            raise DomainError(f"Keitaro отказал: {_reason(body, code)}", status=404 if code == 404 else 502, code="refused")
        if code >= 300 or not isinstance(body, (dict, list)):
            raise DomainError("По этому адресу отвечает не Keitaro. Нужен адрес, на котором открывается админка.", status=422, code="not_keitaro")
        return body

    def _list(self, path: str, **params: Any) -> list[dict[str, Any]]:
        body = self._call("GET", path, params=params)
        if not isinstance(body, list):
            raise DomainError("Keitaro ответил в незнакомом виде.", status=502, code="strange")
        return [x for x in body if isinstance(x, dict) and "id" in x]

    def check(self) -> None:
        self._list("/campaigns", limit=1, offset=0)

    def campaigns(self) -> list[dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}
        for page in range(MAX_PAGES):
            rows = self._list("/campaigns", limit=PAGE, offset=page * PAGE)
            fresh = [r for r in rows if int(r["id"]) not in found]
            found.update({int(r["id"]): r for r in fresh})
            if len(rows) < PAGE or not fresh:  # трекер, который не знает offset, вернёт то же самое
                break
        return list(found.values())

    def offers(self) -> list[dict[str, Any]]:
        return self._list("/offers")

    def flows(self, campaign_id: int) -> list[dict[str, Any]]:
        return self._list(f"/campaigns/{campaign_id}/streams")

    def flow(self, flow_id: int) -> dict[str, Any]:
        return self._object("GET", f"/streams/{flow_id}")

    def set_offers(self, flow_id: int, offers: list[dict[str, Any]]) -> None:
        """Поле offers заменяет список целиком, остальные поля потока Keitaro не трогает."""
        self._object("PUT", f"/streams/{flow_id}", json={"offers": offers})

    def create_campaign(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._object("POST", "/campaigns", json=body)

    def update_campaign(self, campaign_id: int, body: dict[str, Any]) -> None:
        self._object("PUT", f"/campaigns/{campaign_id}", json=body)

    def create_flow(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._object("POST", "/streams", json=body)

    def _object(self, method: str, path: str, **more: Any) -> dict[str, Any]:
        body = self._call(method, path, **more)
        if isinstance(body, list) and len(body) == 1:
            body = body[0]
        if not isinstance(body, dict) or "id" not in body:
            raise DomainError("Keitaro ответил в незнакомом виде.", status=502, code="strange")
        return body


def _reason(body: Any, code: int) -> str:
    if isinstance(body, dict):
        if isinstance(body.get("error"), str):
            return body["error"][:300]
        parts = [f"{field}: {', '.join(map(str, why)) if isinstance(why, list) else why}" for field, why in body.items()]
        if parts:
            return "; ".join(parts)[:300]
    return f"ошибка {code}"
