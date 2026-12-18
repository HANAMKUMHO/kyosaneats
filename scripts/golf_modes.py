"""골프 상황별 점수 — 퇴근 후 혼자 · 회식 2차 · 주말 필드 · 연습장 정기 (각 100점, 근거표 포함).

build_golf() 가 만든 화면용 골프 목록(screens·ranges·ccs)에 modes 를 붙인다. 모르는 값은 절반 또는 낮은 기본값을 주고
근거표에 '미확인'으로 남긴다. 직원 평가(Firebase, place_id = g:…)가 있으면 평판·가격 근거로 쓴다.

  퇴근 후 혼자 (스크린·연습장) : 숙소 도보 30 · 야간 영업 20 · 1인 비용 25 · 혼자 이용 15 · 연습 환경 10
  회식 2차    (스크린)        : 단체실·룸 30 · 늦게까지 25 · 접근 20 · 4인 비용 10 · 평판 15
  주말 필드   (골프장)        : 비회원 주말 예약 30 · 주말 1인 실비용 25 · 이동 20 · 코스·편의 10 · 맛집 동선 15 (+직원 평가 ±5)
  연습장 정기 (연습장)        : 가격 30 · 접근 25 · 시설 25 · 이용 시간 20
  등급 S 85+ · A 75+ · B 65+ · C — 요금을 모르면 A까지, 요금·영업시간 둘 다 모르면 B까지
"""
from __future__ import annotations

import hashlib
import re
import statistics


def gid(kind: str, name: str) -> str:
    return "g:" + hashlib.sha1(f"{kind}:{name}".encode("utf-8")).hexdigest()[:10]


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def close_min(hours: str | None) -> int | None:
    """영업시간 문자열 → 평일 마감(분). 새벽 마감은 다음 날로(02:00 → 26:00). 24시간 = 30:00."""
    h = str(hours or "")
    if not h:
        return None
    if "24시간" in h:
        return 30 * 60
    m = re.search(r"(\d{1,2}):(\d{2})\s*[~\-]\s*(\d{1,2}):(\d{2})", h)
    if not m:
        return None
    e = int(m.group(3)) * 60 + int(m.group(4))
    return e + 24 * 60 if e < 6 * 60 else e


def open_min(hours: str | None) -> int | None:
    h = str(hours or "")
    if "24시간" in h:
        return 0
    m = re.search(r"(\d{1,2}):(\d{2})\s*[~\-]", h)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def hm(v: int | None) -> str:
    if v is None:
        return "미확인"
    if v >= 30 * 60:
        return "24시간"
    return f"{(v // 60) % 24:02d}:{v % 60:02d}" + (" (다음 날)" if v >= 24 * 60 else "")


def staff_summary(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    rt = [float(r["rating"]) for r in rows if str(r.get("rating", "")).strip()]
    sp = [int(r["spent_pp"]) for r in rows if str(r.get("spent_pp", "")).strip().isdigit()]
    tags: dict[str, int] = {}
    for r in rows:
        for t in str(r.get("tags") or "").split(","):
            if t.strip():
                tags[t.strip()] = tags.get(t.strip(), 0) + 1
    return {"count": len(rows), "avg": round(sum(rt) / len(rt), 1) if rt else None,
            "spent_median": int(statistics.median(sp)) if sp else None,
            "top_tags": sorted(tags.items(), key=lambda kv: -kv[1])[:3], "_tags": tags}


def _grade(total: int, price_known: bool, hours_known: bool) -> tuple[int, str]:
    g = 3 if total >= 85 else 2 if total >= 75 else 1 if total >= 65 else 0
    cap = 2 if not price_known else 3
    if not price_known and not hours_known:
        cap = 1
    note = "" if g <= cap else ("요금 미확인 → A까지" if cap == 2 else "요금·영업시간 미확인 → B까지")
    return min(g, cap), note


def _pack(groups: list, why_table, price_known: bool, hours_known: bool, extra_rule: str = "") -> dict:
    total, why = why_table(groups)
    g, note = _grade(total, price_known, hours_known)
    rule = "S 85 · A 75 · B 65 · 그 아래 C" + (f" · {note}" if note else "") + (f" · {extra_rule}" if extra_rule else "")
    return {"total": total, "grade": g, "why": why, "rule": rule, "parts": {w["name"]: w["pt"] for w in why}}


def cost_pts(amount: int | None, best: int, worst: int, full: float, floor: float, unknown: float) -> float:
    if not amount:
        return unknown
    return clamp(full - (amount - best) / (worst - best) * (full - floor), floor, full)


def _hold_closed(o: dict) -> None:
    """폐업·이전 흔적이 있으면 상황별 등급 보류."""
    if o.get("closed_hint"):
        for m in (o.get("modes") or {}).values():
            m["grade"] = None
            m["rule"] = "폐업·이전 흔적 → 등급 보류 (" + str(o["closed_hint"])[:30] + ")"


def add_modes(golf: dict, why_table, staff_rows: dict[str, list], home_walk, home_drive) -> None:
    """golf = build_golf 결과 dict (screens·ranges·ccs). 각 항목에 id·staff·modes 를 붙인다."""
    GEN = [("투비전NX", 10), ("투비전플러스", 8), ("투비전", 7), ("P3+", 10), ("P3", 9), ("P2", 6), ("P1", 4)]
    BRAND = [("NX", 10), ("프렌즈스크린T", 10), ("프렌즈스크린Q", 10), ("SG", 10), ("골프존파크", 8), ("골프존", 6)]

    def staff_of(o, kind):
        o["id"] = gid(kind, o["name"])
        st = staff_summary(staff_rows.get(o["id"], []))
        o["staff"] = {k: v for k, v in (st or {}).items() if not k.startswith("_")} or None
        return st

    def rep_pts(o, st, full):
        """평판 = 플랫폼 평점(후기 수 보정) 1몫 + 직원 평가 1건당 3몫."""
        rt = (o.get("score") or {}).get("rating") or {}
        parts, w = [], []
        if rt.get("n"):
            adj = (rt["score"] * rt["n"] + 9.3 * 50) / (rt["n"] + 50)
            parts.append(clamp((adj - 9.0) / 0.9, 0, 1)); w.append(1.0)
        if st and st.get("avg"):
            parts.append(clamp((st["avg"] - 1) / 4, 0, 1)); w.append(3.0 * st["count"])
        if not w:
            return full * 0.4, "평점·직원 평가 없음 → 40%"
        v = sum(a * b for a, b in zip(parts, w)) / sum(w)
        ev = []
        if rt.get("n"):
            ev.append(f"평점 {rt['score']}({rt['n']:,}건)")
        if st and st.get("avg"):
            ev.append(f"직원 {st['avg']}점 {st['count']}명")
        return v * full, " · ".join(ev)

    # ── 스크린 ──
    for o in golf.get("screens") or []:
        st = staff_of(o, "screen")
        hours, f = o.get("hours"), set((o.get("score") or {}).get("feats") or o.get("feats") or [])
        cm = close_min(hours)
        pr = (o.get("price") or {}).get("amount")
        tbl = o.get("price_table") or {}
        night_price = tbl.get("weekday_night") or pr or (st or {}).get("spent_median")
        walk = home_walk(o["geo"])
        system, brand = str(o.get("system") or ""), str(o.get("brand") or "")
        gen = next((v for k, v in GEN if k in system), None) or next((v for k, v in BRAND if k in brand), 5)
        solo_ok = o.get("solo")
        late = 20 if cm and cm >= 26 * 60 else 16 if cm and cm >= 24 * 60 else 12 if cm and cm >= 23 * 60 else 7 if cm and cm >= 22 * 60 else 2 if cm else 8
        o["walk_home"] = walk
        o.setdefault("modes", {})["solo"] = _pack([
            ("숙소 도보", 30, [("가장 가까운 숙소에서", clamp(30 - 1.5 * max(0, walk - 5), 0, 30), 30, f"도보 {walk}분 (5분 안 만점, 1분마다 -1.5)")]),
            ("야간 영업", 20, [("평일 마감", late, 20, f"{hm(cm)} (02시 이후 만점 · 24시 16 · 23시 12 · 미확인 8)")]),
            ("1인 비용", 25, [("18홀 1인(평일 야간)", cost_pts(night_price, 15000, 35000, 25, 5, 12), 25,
                              (f"{night_price:,}원" + (" · 직원 실지출" if night_price == (st or {}).get("spent_median") and not pr else "")) if night_price else "요금 미확인 → 12점")]),
            ("혼자 이용", 15, [("1인 이용", 15 if solo_ok else 0 if solo_ok is False else 8, 15,
                              "1인 예약 많음·가능 확인" if solo_ok else "1인 불가" if solo_ok is False else "미확인 → 절반 (대부분 1인 가능)")]),
            ("연습 환경", 10, [("기종", gen * 0.6, 6, system or brand or "미확인"),
                              ("무빙·퍼팅", (2 if "무빙" in f else 0) + (2 if {"퍼팅연습", "바닥스크린"} & f else 0), 4, ", ".join(sorted(f & {"무빙", "퍼팅연습", "바닥스크린"})) or "없음·미확인")]),
        ], why_table, bool(night_price), cm is not None)
        rooms, gmax = o.get("rooms") or 0, o.get("group_max") or 0
        group = 18 if ("단체실" in f or gmax >= 8) else 6 if not (f or gmax) else 0
        rp, rev = rep_pts(o, st, 15)
        late2 = 25 if cm and cm >= 26 * 60 else 20 if cm and cm >= 25 * 60 else 14 if cm and cm >= 24 * 60 else 8 if cm and cm >= 23 * 60 else 3 if cm else 10
        o["modes"]["party"] = _pack([
            ("단체실·룸", 30, [("단체실", group, 18, "단체실 있음" if group == 18 else "미확인 → 6점" if group == 6 else "단체실 없음"),
                             ("룸 수", 12 if rooms >= 6 else 8 if rooms >= 4 else 4 if rooms else 6, 12, f"룸 {rooms}개" if rooms else "미확인 → 절반")]),
            ("늦게까지", 25, [("마감", late2, 25, f"{hm(cm)} (02시 이후 만점 · 01시 20 · 24시 14)")]),
            ("접근", 20, [("숙소·미사역 상권 도보", clamp(20 - 1.2 * max(0, walk - 5), 0, 20), 20, f"숙소에서 도보 {walk}분 · 식당에서 출발하면 화면에서 다시 계산")]),
            ("4인 비용", 10, [("4인 1게임", cost_pts(night_price * 4 if night_price else None, 64000, 140000, 10, 2, 5), 10,
                              f"{night_price * 4:,}원" if night_price else "요금 미확인 → 5점")]),
            ("평판", 15, [("평점·직원 평가", rp, 15, rev)]),
        ], why_table, bool(night_price), cm is not None)

    # ── 연습장 ──
    for o in golf.get("ranges") or []:
        st = staff_of(o, "range")
        hours = o.get("hours")
        cm, om = close_min(hours), open_min(hours)
        pr = o.get("price") or {}
        unit = pr.get("per_hour") or pr.get("per_session") or (st or {}).get("spent_median")
        fac = o.get("facility") or {}
        outdoor = (o.get("kind_detail") == "실외")
        walk = home_walk(o["geo"])
        drv = home_drive(o["geo"])
        o["walk_home"], o["drive_home"] = walk, drv
        acc = clamp(25 - 1.2 * max(0, walk - 5), 5, 25) if walk <= 20 else clamp(22 - 1.2 * max(0, drv - 8), 4, 22)
        acc_ev = f"숙소에서 도보 {walk}분" if walk <= 20 else f"숙소에서 차 약 {drv}분(추정)"
        bays = o.get("bays") or 0
        fac_items = [("타석 수", 8 if bays >= 50 else 5 if bays >= 20 else 3 if bays else 3, 8, f"{bays}타석" if bays else "미확인 → 3점")]
        for k, lab, pt in (("putting", "퍼팅", 4), ("approach", "어프로치", 4), ("bunker", "벙커", 3), ("screen_practice", "스크린 연습", 3), ("lesson", "레슨", 3)):
            v = fac.get(k)
            fac_items.append((lab, pt if v else 0 if v is False else pt / 2, pt, "있음" if v else "없음" if v is False else "미확인 → 절반"))
        early = 8 if om is not None and om <= 6 * 60 + 30 else 4 if om is not None and om <= 8 * 60 else 4 if om is None else 1
        latepts = 12 if cm and cm >= 24 * 60 else 9 if cm and cm >= 23 * 60 else 6 if cm and cm >= 22 * 60 else 6 if not cm else 2
        o.setdefault("modes", {})["range"] = _pack([
            ("가격", 30, [("1회·1시간", cost_pts(unit, 15000, 30000, 30, 8, 12), 30,
                          (f"{unit:,}원 · {pr.get('session_note') or ('1시간' if pr.get('per_hour') else '1회')}") if unit else "요금 미확인 → 12점")]),
            ("접근", 25, [("숙소에서", acc, 25, acc_ev)]),
            ("시설", 25, fac_items),
            ("이용 시간", 20, [("이른 오픈", early, 8, hm(om) + " 오픈 (06:30 전 만점)"), ("늦은 마감", latepts, 12, hm(cm) + " 마감 (24시 만점)")]),
        ], why_table, bool(unit), cm is not None)
        o["modes"]["solo"] = _pack([
            ("숙소 도보", 30, [("가장 가까운 숙소에서", clamp(30 - 1.5 * max(0, walk - 5), 0, 30), 30, f"도보 {walk}분")]),
            ("야간 영업", 20, [("평일 마감", 20 if cm and cm >= 26 * 60 else 16 if cm and cm >= 24 * 60 else 12 if cm and cm >= 23 * 60 else 7 if cm and cm >= 22 * 60 else 2 if cm else 8, 20, hm(cm))]),
            ("1인 비용", 25, [("1회·1시간", cost_pts(unit, 15000, 35000, 25, 5, 12), 25, f"{unit:,}원" if unit else "요금 미확인 → 12점")]),
            ("혼자 이용", 15, [("연습장", 15, 15, "연습장은 혼자 이용이 기본")]),
            ("연습 환경", 10, [("시설", clamp(sum(i[1] for i in fac_items) / 25 * 10, 0, 10), 10, "타석·퍼팅·어프로치 등")]),
        ], why_table, bool(unit), cm is not None, "실외 연습장은 차로 가야 해서 도보 점수가 낮음" if outdoor else "")

    # ── 골프장 ──
    VIS = {"yes": (30, "비회원 주말 예약 가능"), "limited": (12, "비회원 주말 예약 제한적"), "no": (0, "비회원 단독 주말 예약 어려움")}
    for o in golf.get("ccs") or []:
        st = staff_of(o, "cc")
        x = o.get("_src") or {}
        gf = x.get("green_fee") or {}
        we = gf.get("weekend")
        cart, caddie = x.get("cart_fee"), x.get("caddie_fee")
        per = we + ((cart or 100000) + (caddie or 150000)) / 4 if we else None
        vis = x.get("visitor_weekend") or ("yes" if x.get("type") == "대중제" else None)
        vp, vev = VIS.get(vis, (10, "확인 안 됨 → 10점"))
        drv = home_drive(o["geo"])
        holes = x.get("holes") or o.get("holes") or 0
        eats = o.get("eats") or []
        eat_pt = clamp(sum((6 if e["grade"] >= 2 else 3 if e["grade"] == 1 else 1) for e in eats), 0, 15)
        adj = clamp(((st or {}).get("avg") or 3) - 3, -2, 2) * 2.5 if st and st.get("count", 0) >= 2 else 0
        groups = [
            ("비회원 주말 예약", 30, [("주말 예약", vp, 30, vev + (f" · {x['visitor_note']}" if x.get("visitor_note") else ""))]),
            ("주말 1인 실비용", 25, [("그린피+카트·캐디(4인 나눔)", cost_pts(int(per) if per else None, 280000, 420000, 25, 5, 10), 25,
                                    (f"약 {int(per):,}원 = 그린피 {we:,} + (카트 {cart or '10만(가정)'} + 캐디 {caddie or '15만(가정)'})÷4" if per else "주말 그린피 미확인 → 10점"))]),
            ("이동", 20, [("숙소에서 차로", clamp(20 - 0.8 * max(0, drv - 25), 4, 20), 20, f"약 {drv}분 추정 (25분 안 만점)")]),
            ("코스·편의", 10, [("홀 수", 4 if holes >= 27 else 3 if holes >= 18 else 1, 4, f"{holes}홀" if holes else "미확인"),
                             ("야간 라운드", 3 if x.get("night") else 0, 3, "있음" if x.get("night") else "없음·미확인"),
                             ("노캐디·셀프", 3 if x.get("no_caddie") else 0, 3, "가능" if x.get("no_caddie") else "불가·미확인")]),
            ("맛집 동선", 15, [("돌아오는 길 맛집", eat_pt, 15, f"채점된 집 {len(eats)}곳" if eats else "근처 채점된 집 없음")]),
        ]
        if adj:
            groups.append(("직원 평가", 5, [("직원 평균", adj + 0.0, 5, f"직원 {st['avg']}점 {st['count']}명 (3점 기준 ±5)")]))
        o["drive_home"] = drv
        o["fees"] = {"green_weekday": gf.get("weekday"), "green_weekend": we, "weekday_range": gf.get("weekday_range"),
                     "weekend_range": gf.get("weekend_range"), "basis": gf.get("basis"), "cart": cart, "caddie": caddie,
                     "per_weekend": int(per) if per else None}
        o["visit"] = {"weekend": vis, "note": x.get("visitor_note"), "booking": x.get("booking") or [],
                      "night": x.get("night"), "no_caddie": x.get("no_caddie")}
        o["modes"] = {"field": _pack(groups, why_table, bool(we), True,
                                     "회원제 골프장은 비회원 주말 예약이 막혀 있는 곳이 많아 예약 가능 여부를 가장 크게 봄")}
        o.pop("_src", None)
    for kind in ("screens", "ranges", "ccs"):
        for o in golf.get(kind) or []:
            _hold_closed(o)
