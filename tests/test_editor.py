"""Редактор целиком: программа, база и учебный Keitaro."""

import httpx
import pytest
from sqlalchemy import func, select

from app.database import run_snapshot
from app.keitaro import Client, clean_url
from app.main import app
from app.models import Change, Connection


def lines(*rows):
    return [{"offer_id": i, "share": s, "active": a} for i, s, a in rows]


def flow(api, campaign_id, flow_id):
    return next(f for f in api.get(f"/api/campaigns/{campaign_id}").json()["flows"] if f["id"] == flow_id)


def save(api, flow_id, base, new):
    return api.put(f"/api/flows/{flow_id}/offers", json={"base": base, "lines": new})


def through(answer):
    """Программа, у которой вместо интернета ответы из теста."""

    class Swap:
        def __enter__(self):
            self.old, app.state.http = app.state.http, httpx.Client(transport=httpx.MockTransport(answer))

        def __exit__(self, *_):
            app.state.http = self.old

    return Swap()


# ---------------------------------------------------------------- подключение


@pytest.mark.parametrize(
    "text,url",
    [
        ("tracker.example.com", "https://tracker.example.com"),
        ("https://t.example.com/admin/?object=campaigns.index#!/x", "https://t.example.com"),
        ("http://10.0.0.5:8080/admin_api/v1/campaigns", "http://10.0.0.5:8080"),
        (" https://e.com/kt/admin ", "https://e.com/kt"),
        ("https://administrator.com/", "https://administrator.com"),
    ],
)
def test_address_from_browser(text, url):
    assert clean_url(text) == url


@pytest.mark.parametrize("bad", ["ftp://a.com", "javascript:alert(1)", "https://user:pass@a.com", "https://", "http://a.com:port"])
def test_bad_address(api, bad):
    assert api.put("/api/connection", json={"url": bad, "key": "k"}).status_code == 422


def test_login_instead_of_key_is_explained(api):
    with through(lambda _: httpx.Response(401, json={"error": "Unauthorized"})):
        answer = api.put("/api/connection", json={"url": "t.example.com", "key": "admin"})
    assert answer.status_code == 422 and "логин и пароль" in answer.json()["detail"]
    assert api.get("/api/connection").json() is None, "неподошедший ключ не запомнили"


def test_key_goes_to_header_and_is_stored_encrypted(api):
    seen = []
    with through(lambda r: seen.append(r) or httpx.Response(200, json=[])):
        assert api.put("/api/connection", json={"url": "https://t.example.com/admin", "key": " my-secret-1234 "}).status_code == 204
    assert str(seen[0].url).startswith("https://t.example.com/admin_api/v1/campaigns?") and seen[0].headers["Api-Key"] == "my-secret-1234"
    assert "my-secret" not in str(seen[0].url)
    shown = api.get("/api/connection")
    assert shown.json() == {"url": "https://t.example.com", "key_tail": "1234", "training": False, "plain": False}
    assert "my-secret" not in shown.text and "my-secret" not in run_snapshot(lambda s: s.scalar(select(Connection.key)))


def test_key_is_not_sent_after_redirect(api):
    seen = []

    def answer(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    with through(answer):
        assert api.put("/api/connection", json={"url": "t.example.com", "key": "k"}).status_code == 422
    assert seen == ["t.example.com"]


@pytest.mark.parametrize(
    "response,words",
    [
        (httpx.Response(200, text="<html>login</html>"), "не Keitaro"),
        (httpx.Response(402, json={"error": "x"}), "лицензия"),
        (httpx.Response(200, json={"error": "Something"}), "Something"),
        (httpx.Response(500, text="oops"), "ошибка 500"),
    ],
)
def test_other_failures_are_explained(api, response, words):
    with through(lambda _: response):
        answer = api.put("/api/connection", json={"url": "t.example.com", "key": "k"})
    assert answer.status_code in (422, 502) and words in answer.json()["detail"]


def test_not_connected(api):
    assert api.get("/api/campaigns").json()["code"] == "not_connected"


# ---------------------------------------------------------------- чтение


def test_all_campaigns_can_be_opened(demo):
    data = demo.get("/api/campaigns").json()
    assert len(data["campaigns"]) == 5 and len(data["offers"]) == 10
    for c in data["campaigns"]:
        assert demo.get(f"/api/campaigns/{c['id']}").json()["flows"]
    first, last = demo.get("/api/campaigns/1").json()["flows"]
    assert first["geo"] == [{"accept": True, "codes": ["DE", "AT"]}] and first["editable"]
    assert not last["editable"] and last["target"] == "https://example.com"
    assert demo.get("/api/campaigns/999").status_code == 404


def test_pages_even_if_tracker_ignores_offset():
    rows = [{"id": i, "name": str(i)} for i in range(2500)]

    def paged(request):
        at, n = int(request.url.params["offset"]), int(request.url.params["limit"])
        return httpx.Response(200, json=rows[at : at + n])

    def stubborn(_):
        return httpx.Response(200, json=rows)

    for answer in (paged, stubborn):
        assert len(Client(httpx.Client(transport=httpx.MockTransport(answer)), "https://t", "k").campaigns()) == 2500


# ---------------------------------------------------------------- запись


def test_save_changes_only_offers(demo):
    raw = lambda: demo.get("/training-keitaro/admin_api/v1/streams/11", headers={"Api-Key": "training"}).json()  # noqa: E731
    before = raw()
    new = lines((1, 50, True), (2, 0, False), (10, 50, True))
    answer = save(demo, 11, lines((1, 70, True), (2, 30, True)), new)
    assert answer.status_code == 200 and answer.json()["changed"] and answer.json()["flow"]["offers"] == new
    after = raw()
    assert [(o["offer_id"], o["share"], o["state"]) for o in after["offers"]] == [(1, 50, "active"), (2, 0, "disabled"), (10, 50, "active")]
    ignore = ("offers", "updated_at")
    assert {k: v for k, v in after.items() if k not in ignore} == {k: v for k, v in before.items() if k not in ignore}


def test_foreign_change_is_not_overwritten(demo):
    """Пока человек правил, другой изменил поток прямо в Keitaro."""
    head = {"Api-Key": "training"}
    demo.put("/training-keitaro/admin_api/v1/streams/11", headers=head, json={"offers": [{"offer_id": 1, "share": 100}]})
    answer = save(demo, 11, lines((1, 70, True), (2, 30, True)), lines((1, 10, True), (2, 90, True)))
    assert answer.status_code == 409 and answer.json()["code"] == "changed"
    assert answer.json()["flow"]["offers"] == lines((1, 100, True))
    assert flow(demo, 1, 11)["offers"] == lines((1, 100, True))


@pytest.mark.parametrize(
    "new,words",
    [
        (lines((1, 70, True), (2, 20, True)), "90 %"),
        (lines((1, 0, False), (2, 0, False)), "хотя бы один"),
        (lines((1, 100, True), (1, 0, False)), "дважды"),
        (lines((1, 100, True), (2, 5, False)), "должна быть 0"),
        (lines((1, 50, True), (777, 50, True)), "777"),
    ],
)
def test_bad_sets_are_refused(demo, new, words):
    base = flow(demo, 1, 11)["offers"]
    answer = save(demo, 11, base, new)
    assert answer.status_code == 422 and words in answer.json()["detail"]
    assert flow(demo, 1, 11)["offers"] == base


def test_flow_without_offers_is_refused(demo):
    assert save(demo, 12, [], lines((1, 100, True))).status_code == 422


def test_undo_returns_exactly_what_was(demo):
    base = flow(demo, 1, 11)["offers"]
    save(demo, 11, base, lines((1, 100, True), (2, 0, False)))
    change = demo.get("/api/campaigns/1").json()["history"][0]
    assert demo.post(f"/api/changes/{change['id']}/undo").status_code == 200
    assert flow(demo, 1, 11)["offers"] == base
    kinds = [h["kind"] for h in demo.get("/api/campaigns/1").json()["history"]]
    assert kinds == ["undo", "save"]
    assert demo.post(f"/api/changes/{change['id']}/undo").status_code == 409, "второй раз возвращать уже нечего"


class Tracker:
    """Поток из одного оффера. Как отвечать на запись, решает тест."""

    def __init__(self, on_put):
        self.offers, self.on_put, self.puts = [{"offer_id": 1, "share": 100, "state": "active"}], on_put, 0

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/offers"):
            return httpx.Response(200, json=[{"id": 1, "name": "A", "state": "active"}, {"id": 2, "name": "B", "state": "active"}])
        if request.method == "PUT":
            self.puts += 1
            return self.on_put(self, request)
        if "/streams/" in path:
            return httpx.Response(200, json=self.body())
        return httpx.Response(200, json=[])

    def body(self):
        return {"id": 5, "campaign_id": 9, "name": "f", "schema": "landings", "state": "active", "offers": self.offers}


NEW = lines((1, 60, True), (2, 40, True))
WROTE = [{"offer_id": 1, "share": 60, "state": "active"}, {"offer_id": 2, "share": 40, "state": "active"}]


def try_save(api, on_put):
    tracker = Tracker(on_put)
    with through(tracker):
        assert api.put("/api/connection", json={"url": "t.example.com", "key": "k"}).status_code == 204
        answer = save(api, 5, lines((1, 100, True)), NEW)
    return answer, tracker


def count():
    return run_snapshot(lambda s: s.scalar(select(func.count()).select_from(Change)))


def test_lost_answer_but_written(api):
    """Ответ потерялся, а запись прошла. Программа перечитывает поток и видит правду."""

    def put(tracker, request):
        tracker.offers = WROTE
        raise httpx.ReadTimeout("slow")

    answer, tracker = try_save(api, put)
    assert answer.status_code == 200 and tracker.puts == 1 and count() == 1


def test_lost_answer_and_not_written(api):
    def put(tracker, request):
        raise httpx.ReadTimeout("slow")

    answer, tracker = try_save(api, put)
    assert answer.status_code == 502 and tracker.puts == 1 and count() == 0


def test_tracker_wrote_something_else(api):
    def put(tracker, request):
        tracker.offers = [{"offer_id": 1, "share": 50, "state": "active"}, {"offer_id": 2, "share": 50, "state": "active"}]
        return httpx.Response(200, json=tracker.body())

    answer, _ = try_save(api, put)
    assert answer.status_code == 502 and answer.json()["code"] == "differs" and count() == 1


# ---------------------------------------------------------------- новая кампания


def new(api, **more):
    body = {"name": "Лампа", "flow": "Основной", "geo": ["US", "CA"], "offer_id": 5, "elsewhere": "https://example.com/x", "request_id": "request-1"}
    return api.post("/api/campaigns", json=body | more)


def test_create(demo):
    answer = new(demo)
    assert answer.status_code == 201
    campaign_id = answer.json()["id"]
    assert next(c for c in demo.get("/api/campaigns").json()["campaigns"] if c["id"] == campaign_id)["active"]
    main, other = demo.get(f"/api/campaigns/{campaign_id}").json()["flows"]
    assert main["geo"][0]["codes"] == ["US", "CA"] and main["offers"] == lines((5, 100, True))
    assert (other["type"], other["target"]) == ("default", "https://example.com/x")
    assert new(demo).json()["id"] == campaign_id, "повторный щелчок не создал вторую"
    assert len(demo.get("/api/campaigns").json()["campaigns"]) == 6


@pytest.mark.parametrize("more,words", [({"geo": ["UK"]}, "GB"), ({"geo": ["XX"]}, "XX"), ({"offer_id": 99}, "оффера"), ({"geo": []}, "остальных стран")])
def test_create_mistakes(demo, more, words):
    answer = new(demo, **more)
    assert answer.status_code == 422 and words in answer.json()["detail"]
    assert len(demo.get("/api/campaigns").json()["campaigns"]) == 5


def test_half_made_campaign_stays_off(api):
    sent = []

    def answer(request):
        sent.append((request.method, request.url.path.rsplit("/", 1)[-1], request.content))
        if request.url.path.endswith("/streams"):
            return httpx.Response(406, json={"name": ["bad"]})
        if request.method == "POST":
            return httpx.Response(200, json={"id": 77})
        return httpx.Response(200, json=[{"id": 5, "name": "Лампа", "state": "active"}])

    with through(answer):
        api.put("/api/connection", json={"url": "t.example.com", "key": "k"})
        result = new(api)
    assert result.status_code == 502 and "№77" in result.json()["detail"] and "name: bad" in result.json()["detail"]
    assert b'"disabled"' in next(body for method, path, body in sent if path == "campaigns" and method == "POST")
    assert not any(method == "PUT" for method, _, _ in sent)


# ---------------------------------------------------------------- прочее


def test_page_and_foreign_site(api):
    page = api.get("/")
    assert "Campaign Editor" in page.text and "script-src 'self'" in page.headers["content-security-policy"]
    assert api.put("/api/connection/training", headers={"Origin": "https://evil.example"}).status_code == 403
