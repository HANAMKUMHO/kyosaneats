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


def load(with_research: bool = True) -> list[dict]:
    """직접 조사 목록 + AI 조사 장부(data/research.enc.json)의 확인된 가게·빈 칸 채움."""
    if not PATH.exists():
        return []
    doc = yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}
    out = [c for c in doc.get("places") or [] if c.get("name") and c.get("geo")]
    if with_research:
        try:
            from sources import research_ledger
            out = research_ledger.apply(out)
        except Exception as e:  # 장부 문제로 정기 갱신이 멈추지 않게
            import logging
            logging.getLogger("curated").warning("AI 조사 장부 반영 건너뜀: %s", e)
    return out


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
                    "note": pk.get("note"),
                    "src_ids": good[:1] if known else []},
        "taste": {"revisit": ev.get("revisit", 9), "side_soup": ev.get("side_soup", 6),
                  "no_decline": ev.get("no_decline", 5), "src_ids": good},
        "serving_speed": ev.get("serving_speed"), "workwear_friendly": ev.get("workwear_friendly"),
        "hygiene_service": ev.get("hygiene_service"), "group_seating": ev.get("group_seating"), "room": ev.get("room"),
        "hours": {k: h.get(k) for k in ("lunch_open", "break_time", "closed", "close", "last_order", "dinner") if h.get(k) is not None},
        "solo": c.get("solo") or {},                   # 저녁 혼밥 조사: order(1인 주문)·seat·drink·menu
        "pros": c.get("pros") or [], "cons": c.get("cons") or [], "keywords": c.get("keywords") or [],
        "tips": [{"text": t, "src_ids": good[:1]} for t in c.get("tips") or []],
        "flags": [{"code": f, "src_ids": good[:2]} for f in c.get("flags") or []],
        "ad_sources": [w["sid"] for w in web if w.get("ad")],
        "confidence": c.get("confidence") or "low",
    }


ROAD_NO = re.compile(r"([가-힣0-9]+(?:로|길))\s*(\d+(?:-\d+)?)")
# 조사 좌표의 정밀도별 짝짓기 허용 거리 (동 중심점·도로 위 임의 지점은 오차가 크다)
RADIUS_BY_SRC = {"daangn": 1500, "osm-poi": 1500, "osm-addr": 1500, "osm-road": 3000, "addr-near": 3000, "dong": 4000}


def _road_no(addr: str) -> str | None:
    m = ROAD_NO.search(str(addr or ""))
    return f"{m.group(1)}{m.group(2)}" if m else None


GENERIC = re.compile(r"주식회사|\(주\)|하남미사|하남|미사역|미사리|미사|검단산|본점|직영점|[0-9]*호점|식당|\([^)]*\)|[^가-힣A-Za-z0-9]")


def _stem(name: str) -> str:
    """짝짓기용 상호 핵심: 지역명·본점·괄호·기호를 뺀 글자."""
    return GENERIC.sub("", core_name(name)) or core_name(name)


def _variants(name: str) -> list[str]:
    """괄호 안 이름도 후보로 ('OSTERIA 308(오스테리아308)' → 오스테리아308)."""
    return [name] + re.findall(r"\(([^)]+)\)", str(name or ""))


def _branch(name: str) -> str:
    """지점명 핵심: 괄호 속 '…점' 또는 마지막 낱말 '…점'에서 하남·직영·역·점을 뺀 글자 ('하남점' → '', '본점' → '본')."""
    n = str(name or "").strip()
    m = re.search(r"\(([^)]*점)\)\s*$", n) or re.search(r"(?:^|\s)(\S+점)$", n)
    if not m:
        return ""
    return re.sub(r"하남|직영|역|점|\s", "", m.group(1))


def branch_conflict(a: str, b: str) -> bool:
    """둘 다 지점명이 있는데 서로 다르면 다른 가게 (예: 본점 ↔ 풍산직영점). 한쪽이 '하남점'처럼 비면 같은 가게로 본다."""
    x, y = _branch(a), _branch(b)
    return bool(x and y and x != y)


def name_sim(a: str, b: str) -> float:
    """두 상호의 닮은 정도(0~1). 괄호 안 이름까지 비교해 가장 높은 값."""
    return max(_sim1(x, y) for x in _variants(a) for y in _variants(b))


def _sim1(a: str, b: str) -> float:
    """가장 긴 공통 글자열 ÷ 짧은 쪽 길이. 한 글자 겹침은 0."""
    x, y = _stem(a), _stem(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    best = 0
    for i in range(len(short)):
        for k in range(len(short), i + best, -1):
            if short[i:k] in long_:
                best = max(best, k - i)
                break
    return best / len(short) if best >= 2 else 0.0


def match(places: dict[str, dict], curated: list[dict], max_m: int = 1500) -> dict[str, str]:
    """공공데이터 식당 ↔ 조사 식당 짝짓기. 반환: 공공데이터 id → 조사 id
    후보: 같은 도로명+건물번호이거나, 조사 좌표에서 허용 거리 안.
    조건: 상호 핵심(지역명·지점명 뺀 글자)이 짧은 쪽의 70% 이상 겹쳐야 함 — '수'·'하남' 같은 우연한 겹침 제외.
    여러 조사 식당이 한 곳을 노리면 닮은 정도·거리가 가장 좋은 짝부터 확정한다.
    짝이 지어지면 화면 좌표는 공공데이터(인허가) 좌표를 쓰고, 이름은 조사 이름을 그대로 쓴다."""
    by_addr: dict[str, list[dict]] = {}
    for p in places.values():
        rn = _road_no(p.get("address"))
        if rn:
            by_addr.setdefault(rn, []).append(p)
    cands = []
    for c in curated:
        rn = _road_no(c.get("address"))
        lim = RADIUS_BY_SRC.get((c.get("geo") or {}).get("src"), max_m)
        same_addr = {p["id"] for p in by_addr.get(rn, [])} if rn else set()
        for p in places.values():
            sim = name_sim(c["name"], p["name"])
            if sim < 0.7:
                continue
            d = haversine_m(p["geo"]["lat"], p["geo"]["lng"], c["geo"]["lat"], c["geo"]["lng"])
            if p["id"] not in same_addr and (d > lim or branch_conflict(c["name"], p["name"])):
                continue
            cands.append((sim + (0.3 if p["id"] in same_addr else 0), -d, p["id"], c["id"]))
    out: dict[str, str] = {}
    used: set[str] = set()
    for _, _, pid, cid in sorted(cands, reverse=True):
        if pid in out or cid in used:
            continue
        out[pid] = cid
        used.add(cid)
    return out
