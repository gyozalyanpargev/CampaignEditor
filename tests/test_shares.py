"""Арифметика долей живёт в браузере, поэтому проверяем её тем же JavaScript через Node.js."""

import json
import random
import shutil
import subprocess

import pytest

from app.config import STATIC_DIR

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="нужен Node.js")


def js(calls):
    code = f"const S=require({json.dumps(str(STATIC_DIR / 'shares.js'))});let t='';process.stdin.on('data',d=>t+=d).on('end',()=>console.log(JSON.stringify(JSON.parse(t).map(([f,...a])=>S[f](...a)))))"
    return json.loads(subprocess.run(["node", "-e", code], input=json.dumps(calls), capture_output=True, text=True, check=True, encoding="utf-8").stdout)


def line(offer_id, share, active=True, pinned=False):
    return {"offer_id": offer_id, "share": share, "active": active, "pinned": pinned}


def shares(lines):
    return [x["share"] for x in lines]


def test_by_hand():
    two = [line(1, 70), line(2, 30)]
    added, off, by_hand, equal, back = js([
        ["turnOn", two, 3], ["turnOff", [line(1, 50), line(2, 30), line(3, 20)], 1], ["set", [line(1, 50), line(2, 30), line(3, 20)], 1, 80],
        ["fill", [line(1, 70), line(2, 20), line(3, 10)], True], ["turnOn", [line(1, 100), line(2, 0, active=False)], 2],
    ])  # fmt: skip
    assert shares(added) == [47, 20, 33], "новый получил среднюю долю, прежние сохранили пропорцию 7 к 3"
    assert shares(off) == [0, 60, 40]
    assert shares(by_hand) == [80, 12, 8] and by_hand[0]["pinned"]
    assert shares(equal) == [34, 33, 33]
    assert shares(back) == [50, 50]


def test_pinned_share_does_not_move():
    lines = [line(1, 40, pinned=True), line(2, 30), line(3, 30)]
    added, too_much = js([["turnOn", lines, 4], ["set", lines, 2, 90]])
    assert shares(added) == [40, 20, 20, 20]
    assert shares(too_much) == [40, 60, 0], "больше свободного взять нельзя"


def test_sum_is_always_100():
    dice, calls = random.Random(1), []
    for _ in range(300):
        n = dice.randint(2, 12)
        lines = [line(i, dice.randint(0, 100)) for i in range(n)]
        calls += [["turnOn", lines, 99], ["turnOff", lines, 0], ["set", lines, 1, dice.randint(0, 100)], ["fill", lines, True]]
    for result in js(calls):
        assert sum(shares(x for x in result if x["active"])) == 100 and all(isinstance(s, int) and s >= 0 for s in shares(result))
