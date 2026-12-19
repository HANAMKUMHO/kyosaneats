"""AI 조사 장부 (data/research.enc.json, 현장 코드로 암호화).

scripts/research.py 가 쓰고, 정기 갱신(collect_apis·screen_with_llm)이 읽는다.
- 실제 매장으로 확인된 곳(verdict=real)은 직접 조사(curated.yml)와 같은 형식으로 목록에 들어간다.
- 유령·배달 전용·폐업·흔적 없음으로 판정된 곳은 화면에서 뺀다.
- 기존 조사 식당의 빈 칸(마감·1인 주문·주차 등)은 patch 로 채운다. 사람이 적은 값은 덮어쓰지 않는다.
후기 원문은 담지 않는다 (요약·숫자·출처 도메인·날짜만).
"""
from __future__ import annotations

import datetime as dt
import logging
import os

from common import DATA, haversine_m, read_json, write_json

log = logging.getLogger("research")
PATH = DATA / "research.enc.json"
# 목록에서 빼는 판정. none(인터넷에 후기·정보 흔적 없음 = 동네 소규모 식당)도 뺌 — 직원 가이드에 올릴 근거가 없어서
# thin(가게는 확인됐으나 정보 부족)은 빼지 않고 '미탐색'으로 남김
NEGATIVE = {"delivery", "closed", "not_restaurant", "filtered", "none"}


def empty() -> dict:
    return {"v": 1, "updated": None, "usd_total": 0.0, "runs": [], "items": {}}


def load(code: str | None = None) -> dict:
    code = code if code is not None else os.environ.get("SITE_PASSCODE", "")
    env = read_json(PATH)
    if not env or not code:
        return empty()
    from crypto_util import decrypt_json
    try:
        led = decrypt_json(env, code)
    except Exception as e:  # 코드가 바뀌었거나 파일이 깨짐 → 비어 있는 장부로 (덮어쓰기 전 경고)
        log.warning("AI 조사 장부를 열지 못했습니다(현장 코드 변경?): %s", e)
        return empty()
    for k, v in empty().items():
        led.setdefault(k, v)
    return led


def save(led: dict, code: str, iterations: int = 300000) -> None:
    from crypto_util import encrypt_json
    led["updated"] = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="seconds")
    write_json(PATH, encrypt_json(led, code, iterations), compact=True)


def negatives(led: dict) -> set[str]:
    """화면에서 뺄 인허가 번호 (유령·배달 전용·폐업·흔적 없음·식당 아님·무료 거르기)."""
    return {str(e.get("src_id")) for e in led.get("items", {}).values()
            if e.get("verdict") in NEGATIVE and e.get("src_id") and not recheck(e)}


def recheck(e: dict) -> bool:
    """예전 방식에서 1단계는 가게를 확인했는데(dinein) 2단계에서 놓쳐 '없음'이 된 곳 → 버리지 말고 다시 조사."""
    return e.get("verdict") == "none" and (e.get("exist") or {}).get("verdict") == "dinein"


def apply(curated: list[dict], led: dict | None = None) -> list[dict]:
    """직접 조사 목록에 AI 조사 결과를 더한다.
    1) 기존 조사 식당의 빈 칸 채우기(patch) — 비어 있는 항목만
    2) 새로 확인된 실제 매장 추가 — 직접 조사 식당과 같은 곳(이름 닮음 + 300m 안)이면 추가하지 않음"""
    led = led if led is not None else load()
    items = led.get("items", {})
    if not items:
        return curated
    by_id = {c.get("id"): c for c in curated}
    filled = 0
    for e in items.values():
        if e.get("kind") == "fill" and e.get("patch") and e.get("target") in by_id:
            filled += _patch(by_id[e["target"]], e["patch"])
    from sources.curated import name_sim
    added = 0
    for e in items.values():
        p = e.get("place")
        if e.get("kind") != "new" or e.get("verdict") != "real" or not p or not p.get("geo"):
            continue
        dup = any(name_sim(c["name"], p["name"]) >= 0.8 and c.get("geo")
                  and haversine_m(c["geo"]["lat"], c["geo"]["lng"], p["geo"]["lat"], p["geo"]["lng"]) <= 300 for c in curated)
        if not dup:
            curated.append(p)
            added += 1
    if filled or added:
        log.info("AI 조사 반영: 새 식당 %d곳 · 빈 칸 채움 %d항목", added, filled)
    return curated


def _patch(c: dict, patch: dict) -> int:
    n = 0
    h = c.setdefault("hours", {}) or {}
    c["hours"] = h
    for k, v in (patch.get("hours") or {}).items():
        if v is not None and h.get(k) in (None, ""):
            h[k] = v
            n += 1
    if patch.get("solo"):
        s = c.get("solo") or {}
        for k, v in patch["solo"].items():
            if v not in (None, [], "") and s.get(k) in (None, [], ""):
                s[k] = v
                n += 1
        c["solo"] = s
    pk = patch.get("parking") or {}
    cur = c.get("parking") or {}
    if pk.get("type") and cur.get("type") in (None, "", "미확인"):
        c["parking"] = {**cur, **{k: v for k, v in pk.items() if v is not None}}
        n += 1
    have = {s.get("domain") for s in c.get("sources") or []}
    for s in patch.get("sources") or []:
        if s.get("domain") and s["domain"] not in have:
            c.setdefault("sources", []).append(s)
            have.add(s["domain"])
    if patch.get("menu") and not c.get("menu"):
        c["menu"] = patch["menu"]; n += 1
    if patch.get("eval"):
        ev = c.get("eval") or {}
        for k, v in patch["eval"].items():
            if k not in ev:
                ev[k] = v; n += 1
        c["eval"] = ev
    for k in ("summary", "pros", "cons", "keywords", "flags"):
        if patch.get(k) and not c.get(k):
            c[k] = patch[k]
    if patch.get("confidence") and c.get("confidence") in (None, "", "low"):
        c["confidence"] = patch["confidence"]
    for t in patch.get("tips") or []:
        tips = c.get("tips") or []
        if t not in tips and len(tips) < 3:
            c["tips"] = tips + [t]
    return n
