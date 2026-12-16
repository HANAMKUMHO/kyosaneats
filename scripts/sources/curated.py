"""직접 조사 데이터(config/curated.yml) — 1차판 기본값.

- `--curated` 실행: API 없이 이 파일만으로 사이트 데이터를 만든다.
- 정기 실행: 공공데이터 목록과 이름·위치로 짝지어 메뉴·주차를 기본값으로 쓰고,
  웹 근거가 부족한 달에는 이 평가로 대신한다 (사람이 확인한 정보가 사라지지 않게).
- 근거 단위: 이용자 후기가 여러 건 모인 페이지는 weight 2, 소개·목록 1건은 weight 1.
  원문은 저장하지 않으므로 excerpt 는 비어 있다.
"""
from __future__ import annotations

import re

import yaml

from common import CONFIG, haversine_m
from sources.evidence import core_name

PATH = CONFIG / "curated.yml"


def load() -> list[dict]:
    if not PATH.exists():
        return []
    doc = yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}
    return [c for c in doc.get("places") or [] if c.get("name") and c.get("geo")]


def evidence(c: dict) -> list[dict]:
    out, k = [], 0
    for s in c.get("sources") or []:
        for _ in range(max(1, int(s.get("weight") or 1))):
            k += 1
            out.append({"sid": f"W{k}", "url": "", "domain": s.get("domain", ""), "date": str(s.get("date") or ""),
                        "ad": bool(s.get("ad")), "own": False, "excerpt": "", "curated": True})
    return out


def menu(c: dict) -> list[dict]:
    month = str(c.get("checked") or "")
    return [{"name": m["name"], "price": int(m["price"]), "unit": m.get("unit", "1인"), "serves": int(m.get("serves") or 1),
             "kind": m.get("kind", "main"), "updated": month, "src": "curated", "conf": 0.7}
            for m in c.get("menu") or [] if int(m.get("price") or 0) > 0]


def assessment(c: dict, web: list[dict]) -> dict:
    """LLM 판정과 같은 형식으로 변환 (근거 번호 = 조사 출처)."""
    good = [w["sid"] for w in web if not w.get("ad")] or [w["sid"] for w in web]
    ev, pk, h = c.get("eval") or {}, c.get("parking") or {}, c.get("hours") or {}
    known = pk.get("type") not in (None, "", "미확인")
    return {
        "prices": [],                                  # 메뉴는 seed 로 반영 (merge_menu 에서 웹보다 우선)
        "parking": {"type": pk.get("type") or "미확인", "peak_difficulty": pk.get("peak"),
                    "suv_ok": True if pk.get("type") == "전용무료" and (pk.get("peak") or 3) <= 2 else None,
                    "src_ids": good[:1] if known else []},
        "taste": {"revisit": ev.get("revisit", 9), "side_soup": ev.get("side_soup", 6),
                  "no_decline": ev.get("no_decline", 5), "src_ids": good},
        "serving_speed": ev.get("serving_speed"), "workwear_friendly": ev.get("workwear_friendly"),
        "hygiene_service": ev.get("hygiene_service"), "group_seating": ev.get("group_seating"), "room": ev.get("room"),
        "hours": {"lunch_open": h.get("lunch_open"), "break_time": h.get("break_time"), "closed": h.get("closed")},
        "pros": c.get("pros") or [], "cons": c.get("cons") or [], "keywords": c.get("keywords") or [],
        "tips": [{"text": t, "src_ids": good[:1]} for t in c.get("tips") or []],
        "flags": [{"code": f, "src_ids": good[:2]} for f in c.get("flags") or []],
        "ad_sources": [w["sid"] for w in web if w.get("ad")],
        "confidence": c.get("confidence") or "low",
    }


ROAD_NO = re.compile(r"([가-힣0-9]+(?:로|길))\s*(\d+(?:-\d+)?)")
# 조사 좌표의 정밀도별 짝짓기 허용 거리 (동 중심점·도로 위 임의 지점은 오차가 크다)
RADIUS_BY_SRC = {"daangn": 1500, "osm-poi": 1500, "osm-addr": 1500, "osm-road": 3000, "dong": 4000}


def _road_no(addr: str) -> str | None:
    m = ROAD_NO.search(str(addr or ""))
    return f"{m.group(1)}{m.group(2)}" if m else None


def match(places: dict[str, dict], curated: list[dict], max_m: int = 1500) -> dict[str, str]:
    """공공데이터 식당 ↔ 조사 식당 짝짓기. 반환: 공공데이터 id → 조사 id
    1순위: 도로명+건물번호가 같고 상호 핵심어가 겹침 (거리 무관)
    2순위: 상호 핵심어 일치 + 거리 (조사 좌표가 대략적일수록 허용 거리 확대)
    짝이 지어지면 화면 좌표는 공공데이터(인허가) 좌표를 쓴다."""
    by_name: dict[str, list[dict]] = {}
    by_addr: dict[str, list[dict]] = {}
    for p in places.values():
        by_name.setdefault(core_name(p["name"]), []).append(p)
        rn = _road_no(p.get("address"))
        if rn:
            by_addr.setdefault(rn, []).append(p)
    out: dict[str, str] = {}
    for c in curated:
        key = core_name(c["name"])
        rn = _road_no(c.get("address"))
        hit = None
        if rn:
            hit = next((p for p in by_addr.get(rn, []) if p["id"] not in out
                        and (key in core_name(p["name"]) or core_name(p["name"]) in key or key[:2] == core_name(p["name"])[:2])), None)
        if hit is None:
            cands = by_name.get(key) or [p for k, ps in by_name.items() if len(key) >= 3 and (key in k or k in key) for p in ps]
            best = min(cands, key=lambda p: haversine_m(p["geo"]["lat"], p["geo"]["lng"], c["geo"]["lat"], c["geo"]["lng"]),
                       default=None)
            lim = RADIUS_BY_SRC.get((c.get("geo") or {}).get("src"), max_m)
            if best and best["id"] not in out and \
                    haversine_m(best["geo"]["lat"], best["geo"]["lng"], c["geo"]["lat"], c["geo"]["lng"]) <= lim:
                hit = best
        if hit:
            out[hit["id"]] = c["id"]
    return out
