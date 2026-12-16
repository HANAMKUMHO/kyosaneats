"""규칙 점수 엔진 — 100점(맛30·기동20·주차20·가성비20·위생10) + 감점, 등급·배지·TPO.
맛 30 = 후기 평가×0.85 + 2.5 + 맛 근거 지표(최대 8, taste_signals.py).

코드로 계산 가능한 부분(거리·주차 유형·예산·직원 평점)은 여기서 계산하고,
글을 읽어야 아는 부분(맛·서빙·위생·분위기)은 LLM 판정값을 받아 직원 근거와 3:1로 섞는다.
근거가 없는 항목은 중간값을 주되 근거 수(ev)를 0으로 남겨 화면에 '근거 부족'으로 표시한다.
"""
from __future__ import annotations

import taste_signals as _ts

_TS_TABLE: dict | None = None


def _ts_table() -> dict:
    global _TS_TABLE
    if _TS_TABLE is None:
        _TS_TABLE = _ts.load()
    return _TS_TABLE

PARKING_PTS = {"전용무료": 12, "건물": 10, "전용유료": 9, "공영": 8, "노상": 5, "없음": 1, "미확인": 6}
PENALTY_CODES = {"SLOW_SERVING", "PARKING_STRICT", "RUDE"}
FLAG_LABELS = {
    "PORTION_DOWN": "최근 양 줄어듦", "OWNER_CHANGED": "사장님 변경", "PRICE_UP": "최근 가격 인상",
    "SLOW_SERVING": "서빙 지연 언급", "PARKING_STRICT": "주차 단속·주차비 언급", "RUDE": "불친절 언급",
    "QUALITY_DOWN": "최근 맛 변화 언급", "CLOSED_RUMOR": "폐업·이전 언급",
}
SOLO_FRIENDLY = ["국밥", "해장국", "분식", "국수", "칼국수", "냉면", "돈까스", "덮밥", "백반", "라멘", "우동", "쌀국수",
                 "김밥", "중화요리", "순두부", "두부", "기사식당", "한식"]
TEAM_FRIENDLY = ["육류", "고기", "삼겹살", "회", "해물", "전골", "찜", "감자탕", "닭", "곱창", "술집", "호프", "족발", "보쌈",
                 "장어", "중화요리", "한정식"]


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def blend(pairs: list[tuple[float | None, float]]) -> float | None:
    """(값, 가중치) 가중평균. 값이 없거나 가중치 0이면 제외."""
    num = den = 0.0
    for v, w in pairs:
        if v is None or w <= 0:
            continue
        num += v * w
        den += w
    return num / den if den else None


def drive_points(m: float) -> int:
    return 10 if m <= 5 else 7 if m <= 10 else 4 if m <= 15 else 0


def walk_points(m: float | None) -> int:
    """직원 거주지 역(미사역)에서 도보 분 → 기동성 점수 (현장 차량 점수와 큰 쪽 적용)."""
    if m is None:
        return 0
    return 10 if m <= 5 else 8 if m <= 10 else 6 if m <= 15 else 3 if m <= 20 else 0


def staff_summary(reviews: list[dict]) -> dict | None:
    if not reviews:
        return None
    tags: dict[str, int] = {}
    waits = []
    for r in reviews:
        for t in str(r.get("tags") or "").split(","):
            t = t.strip()
            if t:
                tags[t] = tags.get(t, 0) + 1
        try:
            if r.get("wait_min") not in ("", None):
                waits.append(float(r["wait_min"]))
        except (TypeError, ValueError):
            pass
    ratings = [float(r["rating"]) for r in reviews if str(r.get("rating", "")).strip()]
    avg = sum(ratings) / len(ratings) if ratings else None
    return {"count": len(reviews), "avg": round(avg, 1) if avg else None,
            "last": max(str(r.get("created_at", ""))[:10] for r in reviews),
            "top_tags": sorted(tags.items(), key=lambda kv: -kv[1])[:3],
            "_tags": tags, "_wait": sum(waits) / len(waits) if waits else None}


def evaluate(p: dict, a: dict | None, staff: dict | None, bud: dict, cfg: dict, n_web: int,
             staff_corrections: list[dict], month: str, first_run: bool) -> dict:
    w = cfg["weights"]
    n_staff = staff["count"] if staff else 0
    w_web, w_staff = float(n_web), float(w["staff_vs_external"] * n_staff)
    st_avg = staff["avg"] if staff and staff["avg"] else None
    tags = (staff or {}).get("_tags", {})
    cat = p["category"]["full"]
    drive = p["access"]["drive_min"]

    # 맛 30
    taste_web = None
    if a and a.get("taste"):
        t = a["taste"]
        taste_web = _clamp(t["revisit"], 0, 15) + _clamp(t["side_soup"], 0, 10) + _clamp(t["no_decline"], 0, 5)
    taste_st = (st_avg - 1) / 4 * 30 if st_avg else None
    taste_raw = blend([(taste_web, w_web), (taste_st, w_staff)])
    # 맛 30 = 후기 평가×0.85 + 기본 2.5 + 맛 근거 지표(0~8: 다코점수·별점·재방문·전문성·인증)
    #   근거 지표가 없는 집은 예전과 거의 같은 점수, 근거가 강한 집은 최대 +5.5점 더 받는다
    sig = _ts.collect(p, a, _ts_table())
    t_bonus, t_why = _ts.bonus(sig)
    taste_base = (taste_raw if taste_raw is not None else 15) * 0.85 + 2.5
    taste = _clamp(taste_base + t_bonus, 0, 30)
    taste_ev = (len(a["taste"]["src_ids"]) if a and a.get("taste") else 0) + n_staff + (1 if t_why else 0)

    # 기동성 20
    serve_web = a.get("serving_speed") if a else None
    serve_st = None
    if staff:
        base = _clamp(10 - staff["_wait"] / 3, 0, 10) if staff["_wait"] is not None else None
        bonus = 10 * tags.get("#50분컷", 0) / n_staff
        serve_st = _clamp((base if base is not None else 5) * 0.6 + bonus * 0.4, 0, 10)
    serving = blend([(serve_web, w_web), (serve_st, w_staff)])
    walk = p["access"].get("home_walk_min")
    speed = max(drive_points(drive), walk_points(walk)) + (serving if serving is not None else 5)

    # 주차·현장 친화 20
    pk = (a or {}).get("parking") or {}
    ptype = (p.get("fixed") or {}).get("parking", {}).get("type") or pk.get("type") or "미확인"
    ppts = PARKING_PTS.get(ptype, 6)
    if pk.get("peak_difficulty"):
        ppts -= _clamp(pk["peak_difficulty"] - 1, 0, 4)
    ppts += 2 * min(1, tags.get("#주차편함", 0)) - 3 * min(1, tags.get("#주차헬", 0))
    if walk is not None and walk <= (cfg.get("home_station") or {}).get("walk_ok_min", 15):
        ppts = max(ppts, 9)                      # 역에서 걸어가는 집은 주차 부담 없음
    ww = a.get("workwear_friendly") if a else None
    parking = _clamp(ppts, 0, 12) + (ww if ww is not None else 4)

    # 가성비 20
    sm, cls = bud["solo_min"], bud["solo_class"]
    if sm is None and cls != "13K_COMBO":
        solo_pts = None
    elif cls == "13K_COMBO" and (sm is None or sm > cfg["budget"]["per_person"]):
        solo_pts = 9
    else:
        solo_pts = 12 if sm <= 10000 else 10 if sm <= cfg["budget"]["per_person"] else 6 if sm <= 15000 else 2
    big = any("양" in x and "많" in x for x in (a or {}).get("pros", [])) or tags.get("#양많음", 0) > 0
    if solo_pts is not None and big:
        solo_pts = min(12, solo_pts + 1)
    t4 = bud.get("team4_normal")
    team_pts = None if not t4 else 8 if t4["in_target"] else 7 if t4["fits"] else 4 if t4["over"] <= 10000 else 1
    value = (solo_pts if solo_pts is not None else 6) + (team_pts if team_pts is not None else 4)

    # 위생·서비스 10
    hy_web = a.get("hygiene_service") if a else None
    hy_st = (st_avg - 1) / 4 * 10 if st_avg else None
    hy = blend([(hy_web, w_web), (hy_st, w_staff)])
    seats = bool(a and (a.get("group_seating") or a.get("room")))
    hygiene = _clamp((hy if hy is not None else 5) + _ts.hygiene_plus(sig), 0, 10)   # 모범음식점·착한가격업소·위생등급

    # 감점
    adj, flags = [], []
    for f in (a or {}).get("flags", []):
        n_w = sum(1 for x in f["src_ids"] if x.startswith("W"))
        n_s = sum(1 for x in f["src_ids"] if x.startswith("S"))
        flags.append({"code": f["code"], "label": FLAG_LABELS.get(f["code"], f["code"]), "since": month,
                      "src": "staff" if n_s and not n_w else "web+staff" if n_s else "web", "n": n_w + n_s})
        if f["code"] in PENALTY_CODES and (n_w >= 3 or n_s >= 2):
            adj.append({"pt": -10, "code": f["code"], "label": FLAG_LABELS[f["code"]]})
    adj = adj[:2]

    parts = {
        "taste": {"pt": round(taste), "max": 30, "by": _by(taste_web, taste_st), "ev": taste_ev},
        "speed": {"pt": round(speed), "max": 20, "by": "rule+" + _by(serve_web, serve_st), "ev": (n_web if serve_web is not None else 0) + n_staff},
        "parking": {"pt": round(parking), "max": 20, "by": "rule+" + _by(ww, None), "ev": len(pk.get("src_ids", [])) + n_staff},
        "value": {"pt": round(value), "max": 20, "by": "rule", "ev": len([m for m in p.get("_menu", [])])},
        "hygiene": {"pt": round(hygiene), "max": 10, "by": _by(hy_web, hy_st), "ev": (n_web if hy_web is not None else 0) + n_staff},
    }
    total = _clamp(sum(v["pt"] for v in parts.values()) + sum(x["pt"] for x in adj), 0, 100)
    evidence = n_web + n_staff

    # 상태·등급
    status, hard_cut = "active", None
    closed_votes = sum(1 for c in staff_corrections if c.get("type") == "폐업")
    if p.get("license") == "폐업" or closed_votes >= 2:
        status, hard_cut = "closed_suspected", "폐업 확인" if p.get("license") == "폐업" else "직원 폐업 제보 2건"
    elif p["_ad_ratio"] >= w["ad_hidden_ratio"] and n_staff == 0 and p["_web_total"] >= 3:
        status, hard_cut = "hidden", "광고성 글 비율 과다"
    elif evidence < w["min_evidence_for_grade"]:
        status = "unexplored"
    g = cfg["grades"]
    grade = None if status != "active" else 3 if total >= g["three"] else 2 if total >= g["two"] else 1 if total >= g["one"] else 0
    t_ok = _ts.verified(sig)
    if grade == 3 and not t_ok:
        grade = 2                              # 맛 근거(외부 점수·인증·방송·업력)가 없으면 S 대신 A까지
    conf = "high" if evidence >= 5 and (a or {}).get("confidence") != "low" else "mid" if evidence >= 3 else "low"

    # TPO
    sv = serving if serving is not None else 5
    est_total = round(2 * drive + (30 - 1.8 * sv) + 20)
    solo_score = 0
    if sm is not None:
        solo_score = 40 + (25 if any(k in cat for k in SOLO_FRIENDLY) else 0) + round((solo_pts or 6) / 12 * 25)
        solo_score += 10 if tags.get("#혼밥가능") else 0
    tpo = {
        "solo": _clamp(solo_score, 0, 100),
        "speed50": _clamp(round(100 - max(0, est_total - 40) * 6), 0, 100),
        "dinner_solo": _clamp(round(solo_score * 0.6 + parts["taste"]["pt"] / 30 * 40), 0, 100) if sm else 0,
        "team": _clamp((40 if seats else 10) + (40 if t4 and t4["fits"] else 15 if t4 else 0)
                       + (20 if any(k in cat for k in TEAM_FRIENDLY) else 0), 0, 100),
    }

    # 배지
    badges = []
    if cls in ("13K_PERFECT", "13K_COMBO") and parts["value"]["pt"] >= 15 and status == "active" and total >= g["one"]:
        badges.append("BIB")
    if tpo["speed50"] >= 70:
        badges.append("SPEED50")
    if t4 and t4["fits"] and tpo["team"] >= 60:
        badges.append("TEAM100K")
    if tpo["solo"] >= 70:
        badges.append("SOLO")
    if n_staff >= 3 and (st_avg or 0) >= 4.2:
        badges.append("STAFF_VERIFIED")
    if status == "unexplored":
        badges.append("UNEXPLORED")
    if p.get("first_seen") == month and not first_run:
        badges.append("NEW")
    badges += _ts.badges(sig)

    return {
        "score": {"total": int(total), "grade": grade, "confidence": conf, "parts": parts, "adj": adj,
                  "hard_cut": hard_cut, "evidence": evidence},
        "status": status, "badges": badges, "tpo": tpo, "flags": flags, "est_lunch_min": est_total,
        "taste_src": {"base": round(taste_base, 1), "bonus": t_bonus, "why": t_why,
                      "dc": sig["dc"], "rating": sig["rating"], "n": sig["n"], "certs": sig["certs"], "media": sig["media"],
                      "years": sig.get("years"), "verified": t_ok},
    }


def _by(web, staff) -> str:
    if web is not None and staff is not None:
        return "llm+staff"
    if staff is not None:
        return "staff"
    if web is not None:
        return "llm"
    return "none"


# ════════════════════════════════════════════════════════════
#  회식 평가 — 점심 등급과 별도 (팀 회식 / 전체 회식)
#  맛30 · 회식 메뉴 적합12 · 예산20 · 자리20 · 위치13 · 분위기·서비스5 = 100
# ════════════════════════════════════════════════════════════
import re as _re
import math as _math

PARTY_MENU = ["육류", "고기", "삼겹", "갈비", "소고기", "목살", "곱창", "막창", "회", "횟집", "막회", "조개", "해물", "전골",
              "찜", "족발", "보쌈", "장어", "야끼니꾸", "닭갈비", "오리", "술집", "이자카야", "포차", "낙곱새", "아구"]
STEW_MENU = ["감자탕", "전골", "찜", "부대찌개", "닭볶음", "샤브"]
COURSE_MENU = ["한정식", "정식", "중화요리", "중식", "코스", "회정식", "흑염소", "백숙"]
BIG_HALL = _re.compile(r"단체석|단체 ?모임|단체 ?회식|단체 ?이용|단체 ?가능|대형|연회|홀|넓은 매장|매장 넓|매장(?:이|은)? ?넓|넓고|테이블\s*\d{2}|\d{2,3}석")


LUNCHY = _re.compile(r"점심|런치|특선|정식|백반|덮밥|갈비탕|곰탕|설렁탕|우거지탕|만둣국|해장|계란찜|뷔페|비빔밥|국밥|해장국|찌개|뚝배기|라면|국수|냉면|우동|공기밥|볶음밥|도시락|김밥|돈까스|돈가스|추가|사리")
LUNCHY2 = _re.compile(r"뷔페|정식|백반|덮밥|세트|돈까스|국밥")
FINISH = _re.compile(r"볶음밥|공기밥|냉면|국수|라면|찌개|된장|짜장|짬뽕|우동|밥")
PARTY_ITEM = _re.compile(r"삼겹|목살|오겹|항정|가브리|갈매기|특수부위|갈비|등심|안심|차돌|우설|살치|안창|채끝|꽃살|눈꽃|모듬|모둠|한판|세트|코스|구이|숯불|주물럭|막회|회$|회\(|회 |방어|광어|우럭|참돔|농어|조개|석화|족발|보쌈|수육|곱창|막창|대창|전골|찜|감자탕|탕수육|깐풍|양장피|오리|백숙|닭볶음|닭갈비|쭈꾸미|주꾸미|낙지|아구|장어|샤브|훠궈|와규|한우|야끼|흑돼지")


POT = _re.compile(r"감자탕|전골|찜$|찜\(|찜 |아구찜|아귀찜|해물찜|갈비찜|조개찜|석화찜|샤브|매운탕|닭볶음탕|부대|훠궈|백숙|닭한마리|아구탕|해물탕|알탕|동태탕|곱창전골")
POT_FINISH = _re.compile(r"볶음밥|공기밥|사리")
_SIZE = _re.compile(r"\s*[\(（]?\s*(소|중|대|특|大|中|小)\s*[\)）]?\s*$")


def party_order(menu: list[dict], n: int, spp: float) -> dict | None:
    """회식 주문.
    - 구이(고기·회 등): 1인 1인분 이상을 2~3가지로 나눠 시키고, 마무리 식사(찌개·냉면·볶음밥 등)를 2명당 1개.
    - 냄비 요리(감자탕·전골·찜·샤브): 대표 냄비 한 가지를 큰 사이즈로 인원만큼, 마무리는 볶음밥·사리만 2명당 1개.
      감자탕집에서 해장국을 따로 시키는 식의 주문은 하지 않는다."""
    from budget import _valid
    sv = lambda m: max(1, int(m.get("serves") or 1))
    allv = _valid(menu)
    v = [m for m in allv if m.get("kind") in ("main", "side")]
    dish = [m for m in v if PARTY_ITEM.search(m["name"]) and not LUNCHY.search(m["name"])]
    pots = [m for m in dish if POT.search(m["name"])]
    grill = [m for m in dish if m not in pots]
    if any(m.get("kind") == "main" for m in grill):           # 육회 같은 곁들이는 빼고 구이 본메뉴로
        grill = [m for m in grill if m.get("kind") == "main"]
    course = [m for m in grill if "코스" in m["name"]]
    need = int(_math.ceil(n * max(1.0, spp - 0.5)))
    lines, total = [], 0
    if course:                                                # 코스집 = 가장 기본 코스 1인 1코스
        m = min(course, key=lambda m: m["price"]); total = m["price"] * n; lines = [f"{m['name']}×{n}"]
    elif grill:
        one = [m for m in allv if m.get("kind") in ("main", "side", "rice") and sv(m) == 1 and m not in dish
               and not _re.search(r"추가|사리|점심|특선|해장|국밥", m["name"])]
        meal = sorted([m for m in one if FINISH.search(m["name"]) and not LUNCHY2.search(m["name"])], key=lambda m: m["price"])
        picks = sorted(grill, key=lambda m: m["price"] / sv(m))[:3]
        cnt, got, i = {}, 0, 0
        while got < need:
            m = picks[i % len(picks)]; cnt[m["name"]] = cnt.get(m["name"], 0) + 1
            got += sv(m); total += m["price"]; i += 1
        lines += [f"{k}×{q}" for k, q in cnt.items()]
        if meal:
            q = int(_math.ceil(n / 2)); total += meal[0]["price"] * q; lines.append(f"{meal[0]['name']}×{q}")
    elif pots:
        sig = ([m for m in pots if sv(m) >= 2] or pots)[0]     # 메뉴판 맨 앞 큰 냄비 = 대표 메뉴
        base = _SIZE.sub("", sig["name"])
        same = [m for m in pots if _SIZE.sub("", m["name"]) == base] or [sig]
        big = max(same, key=lambda m: (sv(m), m["price"]))
        q = int(_math.ceil(need / sv(big))); total = big["price"] * q; lines = [f"{big['name']}×{q}"]
        fin = sorted([m for m in allv if POT_FINISH.search(m["name"]) and not _re.search(r"점심|특선|정식", m["name"])], key=lambda m: m["price"])
        fin = [m for m in fin if "볶음밥" in m["name"]] or fin
        if fin:
            k = int(_math.ceil(n / 2)); total += fin[0]["price"] * k; lines.append(f"{fin[0]['name']}×{k}")
    else:
        base = [m for m in v if m.get("kind") == "main"] or v
        if not base:
            return None
        m = min(base, key=lambda m: m["price"] / sv(m))
        q = int(_math.ceil(n * spp / sv(m))); total = m["price"] * q; lines = [f"{m['name']}×{q}"]
    return {"total": int(total), "lines": lines}


def _party_budget(menu: list[dict], n: int, pp: int, pc: dict, bud_cfg: dict) -> dict | None:
    from budget import alcohol_price
    c = party_order(menu, n, pc["food_servings_per_person"])
    if not c:
        return None
    bottles = int(_math.ceil(n * bud_cfg["drink_level"][pc.get("drink", "normal")]))
    drink = bottles * alcohol_price(menu, bud_cfg)
    total = c["total"] + drink
    per = int(_math.ceil(total / n / 100) * 100)
    return {"n": n, "items": c["lines"] + [f"주류×{bottles}"], "food": c["total"], "drink": drink,
            "total": total, "per_person": per, "cap": pp, "fits": per <= pp, "over": max(0, per - pp)}


def party_evaluate(p: dict, a: dict | None, menu: list[dict], parts: dict, status: str, cfg: dict,
                   verified: bool = True) -> dict:
    pcfg = cfg.get("party") or {}
    cat = p["category"]["full"] if isinstance(p["category"].get("full"), str) else p["category"]["main"] + ">" + p["category"]["sub"]
    text = " ".join([cat, (p.get("curated") or {}).get("summary", ""), *((a or {}).get("pros") or []),
                     *((a or {}).get("keywords") or []), *[t.get("text", "") if isinstance(t, dict) else str(t) for t in (a or {}).get("tips") or []]])
    grp, room = bool(a and a.get("group_seating")), bool(a and a.get("room"))
    big = bool(BIG_HALL.search(text))
    walk, drive = p["access"].get("home_walk_min"), p["access"]["drive_min"]
    from budget import shareables
    share = len(shareables(menu)) > 0
    hy = parts["hygiene"]["pt"]
    taste = parts["taste"]["pt"]                                  # 회식 맛 30 = 점심 맛 점수(근거 지표 포함) 그대로
    menu_fit = 12 if any(k in cat for k in PARTY_MENU) else 10 if any(k in cat for k in STEW_MENU) else 7 if any(k in cat for k in COURSE_MENU) else 5 if share else 2
    walk_pt = 0 if walk is None else 13 if walk <= 5 else 11 if walk <= 10 else 8 if walk <= 15 else 4 if walk <= 20 else 0
    loc = max(walk_pt, 7 if drive <= 5 else 5 if drive <= 10 else 3 if drive <= 15 else 0)   # 퇴근 후 미사역 도보 우선
    mood = round(hy / 10 * 5)
    out = {}
    g = cfg["grades"]
    for kind, label in (("team", "팀 회식"), ("all", "전체 회식")):
        pc = {"food_servings_per_person": 1.5, "drink": "normal", **(pcfg.get(kind) or {})}
        n = int(pc.get("n", 4 if kind == "team" else 25))
        pp = int(round(pc["total"] / n)) if pc.get("total") else int(pc.get("per_person", 30000))
        plan = _party_budget(menu, n, pp, pc, cfg["budget"])
        if plan is None:
            money = 6
        else:
            r = plan["per_person"] / pp
            money = 20 if r <= 0.85 else 18 if r <= 1.0 else 12 if r <= 1.1 else 6 if r <= 1.25 else 2
        if kind == "team":
            seat = 20 if room else 16 if grp else 8 if any(k in cat for k in PARTY_MENU) else 4
        else:
            seat = 20 if grp and big else 0          # 전체 회식: 단체석 + 홀(넓은 매장) 언급이 모두 있어야 함
        pts = {"taste": {"pt": taste, "max": 30}, "menu": {"pt": menu_fit, "max": 12}, "budget": {"pt": money, "max": 20},
               "seat": {"pt": seat, "max": 20}, "location": {"pt": loc, "max": 13}, "mood": {"pt": mood, "max": 5}}
        total = int(_clamp(sum(v["pt"] for v in pts.values()), 0, 100))
        cuts = (["단체석·홀 확인 안 됨"] if kind == "all" and seat == 0 else []) + (["식사 위주 메뉴(회식 부적합)"] if menu_fit <= 2 else [])
        cut = " · ".join(cuts) or None
        grade = None if status != "active" else 3 if total >= g["three"] else 2 if total >= g["two"] else 1 if total >= g["one"] else 0
        if grade == 3 and not verified:
            grade = 2                         # 맛 근거 없으면 S 대신 A까지
        if kind == "all" and seat == 0:
            grade = None                      # 전체 회식 후보에서 제외
        elif cut and grade is not None:
            grade = min(grade, 0)
        out[kind] = {"label": label, "n": n, "per_person_cap": pp, "soft": bool(pc.get("soft")), "total": total, "grade": grade, "parts": pts,
                     "cut": cut, "plan": plan}
    return out
