"""예산 엔진 — 1인 13,000원 분류, 공동 주문 정산 조합, 회식 4인 적합도.

화면(index.html)에도 같은 규칙을 JS로 옮겨 인원·음주 강도를 바꿔 가며 다시 계산한다.

메뉴 항목: {name, price, unit, serves, kind}
  kind: main(식사·주메뉴) / side(사이드·안주) / rice(공기밥·볶음밥 추가) / drink / alcohol
"""
from __future__ import annotations

import math
import re

MIN_ORDER = re.compile(r"(\d)\s*인\s*이상")


def _valid(menu: list[dict]) -> list[dict]:
    return [m for m in menu or [] if isinstance(m.get("price"), (int, float)) and m["price"] > 0]


def singles(menu: list[dict]) -> list[dict]:
    """1인 단품 식사."""
    return [m for m in _valid(menu) if m.get("kind") == "main" and int(m.get("serves") or 1) == 1]


def shareables(menu: list[dict]) -> list[dict]:
    """여럿이 나눠 먹는 2인분 이상 메뉴 (주메뉴·안주)."""
    return [m for m in _valid(menu) if m.get("kind") in ("main", "side") and int(m.get("serves") or 1) >= 2]


def cover(items: list[dict], servings: int) -> dict | None:
    """servings 인분 이상을 가장 싸게 채우는 조합 (중복 주문 허용)."""
    if not items or servings <= 0:
        return None
    INF = float("inf")
    best = [INF] * (servings + 1)
    pick: list[int | None] = [None] * (servings + 1)
    best[0] = 0
    for s in range(1, servings + 1):
        for i, m in enumerate(items):
            prev = max(0, s - int(m.get("serves") or 1))
            c = best[prev] + m["price"]
            if c < best[s]:
                best[s], pick[s] = c, i
    if best[servings] == INF:
        return None
    counts: dict[int, int] = {}
    s = servings
    while s > 0:
        i = pick[s]
        counts[i] = counts.get(i, 0) + 1
        s = max(0, s - int(items[i].get("serves") or 1))
    lines = [{"name": items[i]["name"], "unit": items[i].get("unit", ""), "qty": q, "price": items[i]["price"]}
             for i, q in sorted(counts.items(), key=lambda kv: -items[kv[0]]["price"])]
    return {"total": int(best[servings]), "items": lines}


def label(lines: list[dict]) -> list[str]:
    return [f"{l['name']}{'(' + l['unit'] + ')' if l['unit'] and l['unit'] not in ('1인',) else ''}×{l['qty']}" for l in lines]


def alcohol_price(menu: list[dict], b: dict) -> int:
    al = [m["price"] for m in _valid(menu) if m.get("kind") == "alcohol"]
    return int(min(al)) if al else int(b["default_drink_price"])


def solo(menu: list[dict], b: dict) -> dict:
    pp, margin = b["per_person"], b["over_minor_margin"]
    allm = singles(menu)
    s = [m for m in allm if not MIN_ORDER.search(m.get("name", ""))]   # '2인 이상' 메뉴는 혼자 못 시킴
    solo_min = int(min(m["price"] for m in s)) if s else None
    combo = None
    for m in allm:   # '2인 이상' 1인 가격 메뉴는 그 인원 정산으로 본다
        k = MIN_ORDER.search(m.get("name", ""))
        if k:
            n = max(2, int(k.group(1))); per = int(m["price"])
            cand = {"n": n, "items": [f"{m['name']}×{n}"], "total": per * n, "per_person": per, "fits": per <= pp}
            if combo is None or (cand["fits"], -cand["per_person"]) > (combo["fits"], -combo["per_person"]):
                combo = cand
    sh = shareables(menu)
    shared_meals = [m for m in sh if m.get("kind") == "main"]   # 정산 조합은 나눠 먹는 '식사'로만 (안주·사이드 단독 제외)
    for n in (2, 3, 4):
        c = cover(shared_meals, n)
        if not c:
            continue
        per = int(math.ceil(c["total"] / n / 10) * 10)
        cand = {"n": n, "items": label(c["items"]), "total": c["total"], "per_person": per, "fits": per <= pp}
        if combo is None or (cand["fits"], -cand["per_person"]) > (combo["fits"], -combo["per_person"]):
            combo = cand
    if solo_min is not None and solo_min <= pp:
        cls = "13K_PERFECT"
    elif combo and combo["fits"]:
        cls = "13K_COMBO"
    elif solo_min is not None and solo_min <= pp + margin:
        cls = "13K_OVER_MINOR"
    elif solo_min is not None or sh or combo:
        cls = "OVER"
    else:
        cls = "UNKNOWN"
    return {"solo_class": cls, "solo_min": solo_min,
            "over_amount": (solo_min - pp) if cls == "13K_OVER_MINOR" else 0, "combo": combo}


def team(menu: list[dict], n: int, level: str, b: dict) -> dict | None:
    """n명 회식 최소 비용 조합 (나눠 먹는 메뉴 우선, 없으면 1인분 메뉴) + 주류."""
    need = int(math.ceil(n * b["team_food_servings_per_person"]))
    pool = shareables(menu) or [m for m in _valid(menu) if m.get("kind") == "main"]
    c = cover(pool, need)
    if not c:
        return None
    bottles = int(math.ceil(n * b["drink_level"][level]))
    drink = bottles * alcohol_price(menu, b)
    total = c["total"] + drink
    lo, hi = b["team_target"]
    return {"n": n, "level": level, "items": label(c["items"]) + [f"주류×{bottles}"], "food": c["total"],
            "drink": drink, "total": total, "fits": total <= b["team_cap"], "in_target": lo <= total <= hi,
            "over": max(0, total - b["team_cap"])}


def evaluate(menu: list[dict], b: dict) -> dict:
    out = solo(menu, b)
    out["team4_normal"] = team(menu, 4, "normal", b)
    return out
