"""[채점] 수집 결과 → LLM 판정(배치·캐시) → 근거 검증 → 규칙 점수 합산 → 스키마 검증 → 암호화 저장

  python scripts/screen_with_llm.py            # 실제 채점 (ANTHROPIC_API_KEY 필요)
  python scripts/screen_with_llm.py --mock     # 모의 판정
  python scripts/screen_with_llm.py --force    # 캐시 무시 전체 재채점
  python scripts/screen_with_llm.py --plain    # 확인용 평문 사본을 data/raw/ 에 추가 저장

출력 (저장소 반영)
  data/restaurants.enc.json   화면용 식당 데이터 (암호화)
  data/changes.enc.json       이달의 변화 (암호화)
  data/state.enc.json         전월 스냅샷·점수 이력·LLM 캐시 (암호화)
  data/public_meta.json       갱신 시각·건수 (평문, 민감정보 없음)
원문 본문은 어디에도 저장하지 않는다. LLM 캐시에도 요약 결과만 남는다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.parse

import jsonschema

import budget
import mock_data
import scoring
from common import (place_query, CONFIG, DATA, RAW, SCHEMA_VERSION, SCRIPTS, Http, load_config, log, month_str, now_kst, passcode,
                    read_json, setup_logging, sha1, write_json)
from crypto_util import encrypt_json
from state import load_state, save_state

API = "https://api.anthropic.com/v1"
PARKING_TYPES = ["전용무료", "건물", "전용유료", "공영", "노상", "없음", "미확인"]
UNITS = ["1인", "2인", "3인", "4인", "소", "중", "대", "병", "기타"]
KINDS = ["main", "side", "rice", "drink", "alcohol"]
FLAG_CODES = list(scoring.FLAG_LABELS.keys())
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

SRC = {"type": "array", "items": {"type": "string"}}
NUM = lambda lo, hi: {"type": ["integer", "null"], "minimum": lo, "maximum": hi}
TOOL = {
    "name": "record_assessment",
    "description": "식당 1곳에 대한 근거 기반 평가를 기록한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "prices": {"type": "array", "items": {"type": "object", "properties": {
                "menu": {"type": "string"}, "price": {"type": "integer"}, "unit": {"type": "string", "enum": UNITS},
                "serves": {"type": "integer", "minimum": 1, "maximum": 10}, "kind": {"type": "string", "enum": KINDS},
                "src_ids": SRC}, "required": ["menu", "price", "unit", "serves", "kind", "src_ids"]}},
            "parking": {"type": "object", "properties": {
                "type": {"type": "string", "enum": PARKING_TYPES}, "peak_difficulty": NUM(1, 5),
                "suv_ok": {"type": ["boolean", "null"]}, "src_ids": SRC}, "required": ["type", "src_ids"]},
            "taste": {"type": "object", "properties": {
                "revisit": {"type": "integer", "minimum": 0, "maximum": 15},
                "side_soup": {"type": "integer", "minimum": 0, "maximum": 10},
                "no_decline": {"type": "integer", "minimum": 0, "maximum": 5}, "src_ids": SRC},
                "required": ["revisit", "side_soup", "no_decline", "src_ids"]},
            "serving_speed": NUM(0, 10), "workwear_friendly": NUM(0, 8), "hygiene_service": NUM(0, 10),
            "group_seating": {"type": ["boolean", "null"]}, "room": {"type": ["boolean", "null"]},
            "hours": {"type": "object", "properties": {
                "lunch_open": {"type": ["string", "null"]}, "break_time": {"type": ["string", "null"]},
                "closed": {"type": ["string", "null"]}}},
            "pros": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            "cons": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            "keywords": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
            "tips": {"type": "array", "maxItems": 3, "items": {"type": "object", "properties": {
                "text": {"type": "string"}, "src_ids": SRC}, "required": ["text", "src_ids"]}},
            "flags": {"type": "array", "items": {"type": "object", "properties": {
                "code": {"type": "string", "enum": FLAG_CODES}, "src_ids": SRC}, "required": ["code", "src_ids"]}},
            "ad_sources": SRC,
            "confidence": {"type": "string", "enum": ["low", "mid", "high"]},
        },
        "required": ["prices", "parking", "taste", "pros", "cons", "keywords", "tips", "flags", "ad_sources", "confidence"],
    },
}


# ════════════════════════════════════════════════════════════
#  LLM 호출 (Message Batches 우선, 실패·지연 시 일반 호출)
# ════════════════════════════════════════════════════════════
class Claude:
    def __init__(self, key: str, http: Http, cfg: dict, system: str):
        if not key:
            raise SystemExit("ANTHROPIC_API_KEY 가 없습니다.")
        self.h = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        self.http, self.cfg, self.system = http, cfg["llm"], system

    def params(self, packet: str) -> dict:
        return {"model": self.cfg["model"], "max_tokens": self.cfg["max_tokens"], "system": self.system,
                "tools": [TOOL], "tool_choice": {"type": "tool", "name": TOOL["name"]},
                "messages": [{"role": "user", "content": packet}]}

    @staticmethod
    def parse(message: dict) -> dict | None:
        for block in (message or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == TOOL["name"]:
                return block.get("input")
        return None

    def run(self, items: dict[str, str]) -> dict[str, dict | None]:
        if not items:
            return {}
        out: dict[str, dict | None] = {}
        if self.cfg.get("use_batch_api") and len(items) > 1:
            try:
                out = self.run_batch(items)
            except Exception as e:
                log.warning("배치 처리 실패 → 일반 호출로 전환: %s", e)
        rest = {k: v for k, v in items.items() if out.get(k) is None}
        if rest:
            out.update(self.run_sync(rest))
        return out

    def run_sync(self, items: dict[str, str]) -> dict[str, dict | None]:
        out = {}
        for i, (cid, packet) in enumerate(items.items(), 1):
            try:
                msg = self.http.post_json(f"{API}/messages", "anthropic", headers=self.h, json=self.params(packet), timeout=120)
                out[cid] = self.parse(msg)
            except Exception as e:
                log.warning("LLM 실패(%s): %s", cid, e)
                out[cid] = None
            if i % 20 == 0:
                log.info("  LLM 일반 호출 %d/%d", i, len(items))
        return out

    def run_batch(self, items: dict[str, str]) -> dict[str, dict | None]:
        body = {"requests": [{"custom_id": cid, "params": self.params(pk)} for cid, pk in items.items()]}
        b = self.http.post_json(f"{API}/messages/batches", "anthropic", headers=self.h, json=body, timeout=120)
        bid = b["id"]
        log.info("배치 제출: %s (%d건)", bid, len(items))
        deadline = time.time() + self.cfg["batch_timeout_min"] * 60
        while b.get("processing_status") != "ended":
            if time.time() > deadline:
                try:
                    self.http.post_json(f"{API}/messages/batches/{bid}/cancel", "anthropic", headers=self.h)
                except Exception:
                    pass
                raise TimeoutError("배치 대기 시간 초과")
            time.sleep(30)
            b = self.http.get_json(f"{API}/messages/batches/{bid}", "anthropic", headers=self.h)
        text = self.http.get_text(b["results_url"], "anthropic", headers=self.h)
        return parse_batch_results(text)


def parse_batch_results(jsonl: str) -> dict[str, dict | None]:
    out: dict[str, dict | None] = {}
    for line in jsonl.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        res = row.get("result") or {}
        out[row.get("custom_id", "")] = Claude.parse(res.get("message")) if res.get("type") == "succeeded" else None
    return out


# ════════════════════════════════════════════════════════════
#  근거 패킷 · 판정 검증
# ════════════════════════════════════════════════════════════
def build_packet(p: dict, staff_reviews: list[dict], today: str) -> str | None:
    web = p.get("web") or []
    if not web and not staff_reviews:
        return None
    lines = [f"기준일: {today}", f"식당: {p['name']}", f"분류: {p['category']['full']}",
             f"위치: {p.get('dong') or '하남'} (현장에서 차량 약 {round(p['access']['drive_min'])}분)"]
    if staff_reviews:
        lines.append("[직원 근거 — 신뢰도 3배]")
        for i, r in enumerate(staff_reviews[:10], 1):
            extra = [f"대기 {r['wait_min']}분" if r.get("wait_min") not in ("", None) else "",
                     f"1인 {r['spent_pp']}원" if r.get("spent_pp") not in ("", None) else "",
                     str(r.get("visit_type") or ""), str(r.get("created_at", ""))[:10]]
            lines.append(f"S{i}: ★{r.get('rating')} {r.get('tags') or ''} / {r.get('comment') or ''} / "
                         + " / ".join(x for x in extra if x))
    if web:
        lines.append("[웹 근거]")
        for w in web:
            mark = ", 광고 표식" if w.get("ad") else (", 내돈내산 표기" if w.get("own") else "")
            lines.append(f"{w['sid']} ({w.get('date') or '날짜 미상'}{mark}): {w['excerpt']}")
    return "\n".join(lines)


def _short(s, n: int) -> str:
    s = re.sub(r"[\"'“”‘’«»「」『』]", "", str(s or "")).strip()
    return s[:n]


def sanitize(a: dict | None, valid: set[str]) -> dict | None:
    """LLM 출력 검증: 범위 제한, 근거 번호 확인, 길이 제한. 근거 없는 항목은 버림."""
    if not isinstance(a, dict):
        return None
    ok_src = lambda ids: [i for i in (ids or []) if i in valid]
    num = lambda v, lo, hi: None if v is None or not isinstance(v, (int, float)) else max(lo, min(hi, int(round(v))))
    out: dict = {}
    out["prices"] = []
    for x in a.get("prices") or []:
        try:
            price = int(x.get("price"))
        except (TypeError, ValueError):
            continue
        src = ok_src(x.get("src_ids"))
        if src and 500 <= price <= 1_000_000 and str(x.get("menu", "")).strip():
            out["prices"].append({"menu": _short(x["menu"], 20), "price": price,
                                  "unit": x.get("unit") if x.get("unit") in UNITS else "기타",
                                  "serves": num(x.get("serves"), 1, 10) or 1,
                                  "kind": x.get("kind") if x.get("kind") in KINDS else "main", "src_ids": src})
    pk = a.get("parking") or {}
    out["parking"] = {"type": pk.get("type") if pk.get("type") in PARKING_TYPES else "미확인",
                      "peak_difficulty": num(pk.get("peak_difficulty"), 1, 5),
                      "suv_ok": pk.get("suv_ok") if isinstance(pk.get("suv_ok"), bool) else None,
                      "src_ids": ok_src(pk.get("src_ids")),
                      "note": str(pk["note"])[:40] if pk.get("note") else None}
    if not out["parking"]["src_ids"]:
        out["parking"].update(type="미확인", peak_difficulty=None, suv_ok=None, note=None)
    t = a.get("taste") or {}
    t_src = ok_src(t.get("src_ids"))
    out["taste"] = {"revisit": num(t.get("revisit"), 0, 15) or 0, "side_soup": num(t.get("side_soup"), 0, 10) or 0,
                    "no_decline": num(t.get("no_decline"), 0, 5) if t.get("no_decline") is not None else 5,
                    "src_ids": t_src} if t_src else None
    out["serving_speed"] = num(a.get("serving_speed"), 0, 10)
    out["workwear_friendly"] = num(a.get("workwear_friendly"), 0, 8)
    out["hygiene_service"] = num(a.get("hygiene_service"), 0, 10)
    out["group_seating"] = a.get("group_seating") if isinstance(a.get("group_seating"), bool) else None
    out["room"] = a.get("room") if isinstance(a.get("room"), bool) else None
    h = a.get("hours") or {}
    bt = str(h.get("break_time") or "")
    out["hours"] = {"lunch_open": h.get("lunch_open") if HHMM.match(str(h.get("lunch_open") or "")) else None,
                    "break_time": bt if re.match(r"^\d{2}:\d{2}-\d{2}:\d{2}$", bt) else None,
                    "closed": h.get("closed") if str(h.get("closed") or "") in list("월화수목금토일") else None}
    out["pros"] = [_short(x, 15) for x in (a.get("pros") or [])[:3] if _short(x, 15)]
    out["cons"] = [_short(x, 15) for x in (a.get("cons") or [])[:3] if _short(x, 15)]
    out["keywords"] = [_short(x, 12) for x in (a.get("keywords") or [])[:5] if _short(x, 12)]
    out["tips"] = [{"text": _short(x.get("text"), 30), "src_ids": ok_src(x.get("src_ids"))}
                   for x in (a.get("tips") or [])[:3] if ok_src(x.get("src_ids")) and _short(x.get("text"), 30)]
    out["flags"] = [{"code": x["code"], "src_ids": ok_src(x.get("src_ids"))}
                    for x in (a.get("flags") or []) if x.get("code") in FLAG_CODES and ok_src(x.get("src_ids"))]
    out["ad_sources"] = ok_src(a.get("ad_sources"))
    out["confidence"] = a.get("confidence") if a.get("confidence") in ("low", "mid", "high") else "low"
    return out


# ════════════════════════════════════════════════════════════
#  메뉴 병합 (직원 > 시드 > 웹)
# ════════════════════════════════════════════════════════════
def merge_menu(p: dict, a: dict | None, staff_prices: list[dict], month: str) -> list[dict]:
    seen: dict[str, dict] = {}
    key = lambda name, unit: re.sub(r"\s+", "", str(name)) + "|" + str(unit)
    dates = {w["sid"]: (w.get("date") or "")[:7] for w in p.get("web") or []}
    for x in (a or {}).get("prices") or []:
        upd = max((dates.get(s, "") for s in x["src_ids"]), default="") or month
        ads = set((a or {}).get("ad_sources") or []) | {w["sid"] for w in p.get("web") or [] if w.get("ad")}
        conf = 0.4 if all(s in ads for s in x["src_ids"]) else 0.6
        seen[key(x["menu"], x["unit"])] = {"name": x["menu"], "price": x["price"], "unit": x["unit"], "serves": x["serves"],
                                           "kind": x["kind"], "updated": upd, "src": "web", "conf": conf}
    for x in p.get("seed_menu") or []:
        seen[key(x["name"], x["unit"])] = dict(x)
    for x in sorted(staff_prices, key=lambda r: str(r.get("created_at", ""))):
        try:
            seen[key(x["menu_name"], x["unit"])] = {"name": x["menu_name"], "price": int(x["price"]), "unit": x["unit"],
                                                    "serves": int(x.get("serves") or 1), "kind": "main",
                                                    "updated": str(x.get("created_at", ""))[:7], "src": "staff", "conf": 0.95}
        except (TypeError, ValueError):
            continue
    return sorted(seen.values(), key=lambda m: (KINDS.index(m["kind"]) if m["kind"] in KINDS else 9, m["price"]))


# ════════════════════════════════════════════════════════════
#  메인
# ════════════════════════════════════════════════════════════

def build_golf(cfg: dict, items: list | None = None) -> dict | None:
    """config/golf.yml → 화면용 골프 목록.

    - 미사역 도보 분·골프장 거리 계산
    - 점수(100)·등급: 스크린 = 평판 40 · 가격 20 · 도보 20 · 시설 20
                      골프장 = 접근 40 · 비회원 이용 25 · 규모 15 · 가는 길 맛집 20
    - 골프 뒤 식사 추천: 스크린은 걸어서 12분 안, 골프장은 미사역으로 돌아오는 길(우회 3km 안)
    """
    import math
    import yaml
    p = CONFIG / "golf.yml"
    if not p.exists():
        return None
    g = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    hs = cfg.get("home_station") or {}
    if not hs.get("lat"):
        return None
    rf, speed = float(hs.get("road_factor", 1.25)), float(hs.get("m_per_min", 70))
    station = {"lat": float(hs["lat"]), "lng": float(hs["lng"])}

    def km(a: dict, b: dict) -> float:
        r, la1, la2 = 6371.0, math.radians(a["lat"]), math.radians(b["lat"])
        h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(math.radians(b["lng"] - a["lng"]) / 2) ** 2
        return 2 * r * math.asin(math.sqrt(h))

    walk = lambda a, b: max(1, round(km(a, b) * 1000 * rf / speed))
    grade_of = lambda t, ok_s=True: 3 if t >= 85 and ok_s else 2 if t >= 75 else 1 if t >= 65 else 0
    clamp = lambda v, lo, hi: max(lo, min(hi, v))

    # 식당 후보: 채점된 곳만, 점수·좌표 있는 곳
    pool = [r for r in (items or []) if r.get("geo") and r["score"].get("grade") is not None and r["status"] != "unexplored"]

    def eat_card(r: dict, extra: dict) -> dict:
        b = r.get("budget") or {}
        return {"id": r["id"], "name": r["name"], "cat": r["category"].get("sub") or r["category"]["main"],
                "grade": r["score"]["grade"], "total": r["score"]["total"],
                "solo": b.get("solo_min"), **extra}

    def eats_walk(geo: dict, n: int = 3) -> list:
        c = []
        for r in pool:
            w = walk(geo, r["geo"])
            if w <= 12:
                c.append((r["score"]["total"] - 1.5 * w, r, w))
        c.sort(key=lambda x: -x[0])
        return [eat_card(r, {"walk_min": w}) for _, r, w in c[:n]]

    def eats_route(geo: dict, n: int = 3) -> list:
        """골프장 근처이거나 미사역으로 돌아오는 길에 있는 집 — 골프장에서 가까울수록 우선."""
        base = km(geo, station)
        c = []
        for r in pool:
            near = km(geo, r["geo"])
            d = near + km(r["geo"], station) - base        # 돌아오는 길에서 벗어나는 거리
            if d <= 3.0 or near <= 5.0:
                c.append((r["score"]["total"] - 2.5 * near - 3 * d, r, d, near))
        c.sort(key=lambda x: -x[0])
        return [eat_card(r, {"detour_km": round(d, 1), "from_cc_km": round(near, 1)}) for _, r, d, near in c[:n]]

    def price(x):
        if not isinstance(x, dict) or not x.get("amount"):
            return None
        return {"amount": int(x["amount"]), "range": x.get("range"), "src": str(x.get("src") or "")[:30]}

    # 기종 세대 — 각 브랜드의 현행 주력 라인을 만점으로
    BRAND_PTS = [("NX", 10), ("프렌즈스크린T", 10), ("프렌즈스크린Q", 10), ("SG", 10), ("골프존파크", 8), ("골프존", 6)]
    SYSTEM_PTS = [("투비전NX", 10), ("투비전플러스", 8), ("투비전", 7), ("P3+", 10), ("P3", 9), ("P2", 6), ("P1", 4)]

    def late_open(h: str) -> bool:
        """새벽 1시 이후까지 여는지 — '24시간', 마감 01~06시 또는 25:00 표기"""
        if "24시간" in h:
            return True
        ends = re.findall(r"~\s*(\d{1,2}):\d{2}", h)
        return any(1 <= int(e) <= 6 or int(e) >= 25 for e in ends)

    FEAT_ORDER = ["무빙", "바닥스크린", "왼손", "퍼팅연습", "샌드연습", "단체실", "새벽", "주차", "장비보관", "의류대여", "프로레슨"]

    def screen_score(o: dict, x: dict) -> dict:
        rt = x.get("rating") or {}
        sc, n = float(rt.get("score") or 0), int(rt.get("n") or 0)
        f, full, no = set(x.get("feats") or []), bool(x.get("feats_full")), set(x.get("feats_no") or [])
        if late_open(str(x.get("hours") or "")):
            f.add("새벽")
        has = lambda k: 1.0 if k in f else 0.0 if (full or k in no) else 0.5
        brand, system = str(x.get("brand") or ""), str(x.get("system") or "")
        gen = next((v for k, v in SYSTEM_PTS if k in system), None) if system else None
        if gen is None:
            gen = next((v for k, v in BRAND_PTS if k in brand), 5)
        # 장비·플레이 25: 기종 10 · 무빙플레이트 6 · 바닥스크린 4 · 좌타석 2 · 퍼팅/샌드 연습 3
        equip = round(gen + 6 * has("무빙") + 4 * has("바닥스크린") + 2 * has("왼손")
                      + 3 * max(has("퍼팅연습"), has("샌드연습")), 1)
        # 단체·2차 15: 단체실 7 · 새벽영업 4 · 빈손 이용(장비보관·의류대여) 2 · 룸 6개 이상 2
        group = round(7 * has("단체실") + 4 * has("새벽") + 2 * max(has("장비보관"), has("의류대여"))
                      + 2 * (1.0 if (x.get("rooms") or 0) >= 6 else 0.5 if not x.get("rooms") else 0.0), 1)
        # 접근 20: 미사역 도보 14 · 주차 6
        walk_pt = clamp(14 - 0.7 * max(0, o["walk_min"] - 5), 2, 14)
        access = round(walk_pt + 6 * has("주차"), 1)
        # 가격 15: 1.4만원 만점 → 2.8만원 3점, 모름 7.5
        pr = o.get("price")
        val = 7.5 if not pr else round(clamp(15 - (pr["amount"] - 14000) / 14000 * 12, 3, 15), 1)
        # 평판 25: 후기 적으면 평균(9.3) 쪽으로 당겨서
        adj = (sc * n + 9.3 * 50) / (n + 50)
        rep = round(clamp((adj - 9.0) / 0.9, 0, 1) * 25, 1)
        t = round(equip + group + access + val + rep)
        party = round(group / 15 * 40 + walk_pt / 14 * 30 + val / 15 * 15 + rep / 25 * 15)
        known = sorted(f, key=lambda k: FEAT_ORDER.index(k) if k in FEAT_ORDER else 99)
        return {"total": t, "grade": grade_of(t, n >= 300) if n else None,       # 평점 정보 없으면 평가 보류
                "party": party, "parts": {"장비": equip, "단체·2차": group, "접근": access, "가격": val, "평판": rep},
                "rating": {"score": sc, "n": n} if n else None, "feats": known, "feats_full": full}

    def cc_score(o: dict, x: dict) -> dict:
        acc = round(clamp(40 - 1.5 * max(0, o["drive_min"] - 15), 10, 40), 1)
        use = {"대중제": 25, "반회원제": 20, "회원제": 8}.get(str(x.get("type") or ""), 12)
        size = 15 if (x.get("holes") or 0) >= 18 else 8
        eats = o.get("eats") or []
        food = clamp(sum((6 if e["grade"] >= 2 else 3 if e["grade"] == 1 else 1) * (1 if e["from_cc_km"] <= 10 else 0.6) for e in eats), 0, 20)
        t = round(acc + use + size + food)
        return {"total": t, "grade": grade_of(t), "parts": {"접근": acc, "비회원 이용": use, "규모": size, "맛집 동선": food}}

    def place(x: dict, kind: str) -> dict | None:
        geo = x.get("geo") or {}
        if not (geo.get("lat") and geo.get("lng")):
            return None
        geo = {"lat": float(geo["lat"]), "lng": float(geo["lng"])}
        d = km(station, geo)
        o = {"name": x["name"], "kind": kind, "q": x.get("q") or None, "address": x.get("address") or x.get("area"),
             "geo": geo, "km": round(d, 1)}
        for k in ("brand", "hours", "rooms", "bays", "holes", "area", "type", "feats", "system", "parking_n", "spec_src"):
            if x.get(k) is not None:
                o[k] = x[k]
        if kind == "cc":
            o["drive_min"] = round(d * 1.4 / 40 * 60)   # 도로 1.4배 · 평균 40km/h 추정
            o["eats"] = eats_route(geo)
            o["score"] = cc_score(o, x)
        else:
            o["walk_min"] = round(d * 1000 * rf / speed)
            o["price"] = price(x.get("price"))
            o["eats"] = eats_walk(geo)
            if kind == "screen":
                o["score"] = screen_score(o, x)
        return o

    rank = lambda o: (o["score"]["grade"] is None, -o["score"]["total"], o.get("walk_min", 0))
    scr = sorted(filter(None, (place(x, "screen") for x in g.get("screens") or [])), key=rank)
    rng = sorted(filter(None, (place(x, "range") for x in g.get("ranges") or [])), key=lambda o: o["walk_min"])
    ccs = sorted(filter(None, (place(x, "cc") for x in g.get("ccs") or [])), key=rank)
    for i, o in enumerate(scr):
        o["rank"] = i + 1
    for i, o in enumerate(ccs):
        o["rank"] = i + 1
    if not (scr or rng or ccs):
        return None
    return {"month": str(g.get("month") or ""), "price_note": g.get("price_note") or "",
            "station": {"label": hs.get("label") or "미사역", **station},
            "screens": scr, "ranges": rng, "ccs": ccs}

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--force", action="store_true", help="LLM 캐시 무시")
    ap.add_argument("--plain", action="store_true", help="확인용 평문 사본 저장 (data/raw/, 저장소 미반영)")
    args = ap.parse_args()
    setup_logging()

    col = read_json(RAW / "collected.json")
    if not col:
        raise SystemExit("data/raw/collected.json 이 없습니다. collect_apis.py 를 먼저 실행하세요.")
    mock = args.mock or col.get("mock")
    cfg = load_config(mock)
    code = passcode()
    month = col["month"]
    today = now_kst().strftime("%Y-%m-%d")
    state = load_state(code, bool(mock))
    # 비교 기준 = 전월 스냅샷 (같은 달 재실행이면 그 달 이전 기준을 그대로 사용)
    snap_prev = (state.get("prev_snapshot") or {}) if state.get("month") == month else (state.get("snapshot") or {})
    first_run = not snap_prev
    system = (SCRIPTS / "prompts" / f"{cfg['llm']['prompt_version']}.md").read_text(encoding="utf-8")
    http = Http(min_interval=0.2)

    staff = col.get("staff") or {}
    by_place = lambda rows: _group(rows or [], "place_id")
    st_reviews, st_prices, st_corr = by_place(staff.get("reviews")), by_place(staff.get("prices")), by_place(staff.get("corrections"))

    # ── 1. 패킷 · 캐시 확인 ─────────────────────────────────
    cache: dict = state.get("llm_cache") or {}
    packets: dict[str, tuple[str, str]] = {}
    for p in col["places"]:
        pk = build_packet(p, st_reviews.get(p["id"], []), today)
        if pk:
            h = sha1(cfg["llm"]["prompt_version"] + "|" + cfg["llm"]["model"] + "|" + pk)
            packets[p["id"]] = (h, pk)
    need = {_cid(pid): pk for pid, (h, pk) in packets.items() if args.force or h not in cache}
    log.info("LLM 대상 %d곳 (캐시 재사용 %d, 신규 호출 %d)", len(packets), len(packets) - len(need), len(need))

    # ── 2. LLM 판정 ────────────────────────────────────────
    if mock:
        results = {}
        for p in col["places"]:
            if _cid(p["id"]) in need:
                results[_cid(p["id"])] = mock_data.assessment(p["src_id"], p.get("web") or [])
    elif need:
        results = Claude(os.environ.get("ANTHROPIC_API_KEY", ""), http, cfg, system).run(need)
    else:
        results = {}
    failed = 0
    for pid, (h, _) in packets.items():
        r = results.get(_cid(pid))
        if r is not None:
            cache[h] = r
        elif _cid(pid) in need:
            failed += 1
    if failed:
        log.warning("LLM 판정 실패 %d곳 — 규칙 점수만으로 처리", failed)

    curated_month = next((str(p["curated"].get("checked") or "") for p in col["places"] if p.get("curated")), "")
    curated_month = curated_month.replace("-", ".")
    # ── 3. 합산 ────────────────────────────────────────────
    items, snapshot, used_hashes = [], {}, set()
    used_curated = 0
    for p in col["places"]:
        h = packets.get(p["id"], (None, None))[0]
        if h:
            used_hashes.add(h)
        web = p.get("web") or []
        valid = {w["sid"] for w in web} | {f"S{i}" for i in range(1, len(st_reviews.get(p["id"], [])) + 1)}
        a = sanitize(cache.get(h), valid) if h else None
        # 직접 조사 기본값: 웹 근거가 부족하거나 판정이 없으면 조사 평가로 대신
        n_live = len([w for w in web if not w.get("ad")])
        if p.get("curated_assessment") and (a is None or n_live < cfg["weights"]["min_evidence_for_grade"]):
            web = p["curated_web"]
            valid = {w["sid"] for w in web}
            a = sanitize(p["curated_assessment"], valid)
            p["web"] = web
            p["_by_curated"] = True
            used_curated += 1
        ads = {w["sid"] for w in web if w.get("ad")} | set((a or {}).get("ad_sources") or [])
        p["_web_total"] = len(web)
        p["_ad_ratio"] = (len(ads) / len(web)) if web else 0
        n_web = len([w for w in web if w["sid"] not in ads])
        menu = merge_menu(p, a, st_prices.get(p["id"], []), month)
        p["_menu"] = menu
        bud = budget.evaluate(menu, cfg["budget"])
        st = scoring.staff_summary(st_reviews.get(p["id"], []))
        ev = scoring.evaluate(p, a, st, bud, cfg, n_web, st_corr.get(p["id"], []), month, first_run)
        if p.get("_by_curated"):
            for part in ev["score"]["parts"].values():
                part["by"] = part["by"].replace("llm", "curated")

        prev = snap_prev.get(p["id"]) or {}
        trend = ev["score"]["total"] - prev["total"] if prev.get("total") is not None and ev["status"] == "active" \
            and prev.get("status") == "active" else 0
        snapshot[p["id"]] = {"name": p["name"], "total": ev["score"]["total"], "grade": ev["score"]["grade"],
                             "status": ev["status"], "zone": p["access"]["zone"], "first_seen": p.get("first_seen") or month}
        hist = [x for x in (state.get("history") or {}).get(p["id"], []) if x.get("m") != month]
        (state.setdefault("history", {}))[p["id"]] = (hist + [{"m": month, "t": ev["score"]["total"]}])[-6:]
        if ev["status"] in ("hidden", "closed_suspected"):
            continue
        tips_min = cfg["weights"]["min_tip_sources"]
        items.append({
            "id": p["id"], "name": p["name"], "reg_name": p.get("reg_name") if p.get("reg_name") != p["name"] else None, "category": {"main": p["category"]["main"], "sub": p["category"]["sub"]},
            "address": p["address"], "geo": p["geo"],
            "links": {"kakao": p["links"].get("kakao", ""), "google_place_id": None,
                      "naver_search": "https://map.naver.com/p/search/" + urllib.parse.quote(place_query(p["name"]))},
            "phone": p.get("phone"), "access": p["access"],
            "parking": {"type": (a or {}).get("parking", {}).get("type", "미확인") if a else "미확인",
                        "peak": (a or {}).get("parking", {}).get("peak_difficulty") if a else None,
                        "suv_ok": (a or {}).get("parking", {}).get("suv_ok") if a else None,
                        "note": (a or {}).get("parking", {}).get("note") if a else None,
                        "src": "web" if a and a["parking"]["src_ids"] else "unknown",
                        **((p.get("fixed") or {}).get("parking") or {})},
            "hours": (a or {}).get("hours") or {"lunch_open": None, "break_time": None, "closed": None},
            "menu": menu, "budget": bud, "tpo": ev["tpo"], "score": ev["score"], "badges": ev["badges"], "taste_src": ev["taste_src"],
            "party": scoring.party_evaluate(p, a, menu, ev["score"]["parts"], ev["status"], cfg, ev["taste_src"]["verified"]),
            "facts": {"pros": (a or {}).get("pros", []), "cons": (a or {}).get("cons", []), "keywords": (a or {}).get("keywords", [])},
            "tips": [{"text": t["text"], "src": "staff" if all(s.startswith("S") for s in t["src_ids"]) else
                      ("curated" if p.get("_by_curated") else "web"),
                      "n": len(t["src_ids"])} for t in (a or {}).get("tips", []) if len(t["src_ids"]) >= tips_min],
            "flags": ev["flags"],
            "staff": {k: v for k, v in (st or {"count": 0, "avg": None, "last": None, "top_tags": []}).items() if not k.startswith("_")},
            "signals": {"web_sources": len(web), "ad_ratio": round(p["_ad_ratio"], 2),
                        "last_seen": max([w.get("date") or "" for w in web], default="") or None,
                        "mentions": (p.get("popularity") or {}).get("mentions", 0),
                        "license": p.get("license") or "미확인"},
            "refs": [{"domain": w["domain"], "url": w["url"], "date": w.get("date"), "ad": w["sid"] in ads} for w in web[:3]],
            "status": ev["status"], "trend": trend, "est_lunch_min": ev["est_lunch_min"], "first_seen": p.get("first_seen"),
        })

    items.sort(key=lambda x: (x["access"]["zone"], x["status"] != "active", -x["score"]["total"]))

    # ── 4. 이달의 변화 ──────────────────────────────────────
    cur_ids = {p["id"] for p in col["places"]}
    changes = {"month": month, "first_run": first_run, "new": [], "up": [], "down": [], "closed": []}
    if not first_run:
        for it in items:
            prev = snap_prev.get(it["id"])
            if not prev:
                changes["new"].append({"id": it["id"], "name": it["name"], "zone": it["access"]["zone"]})
            elif it["trend"] >= 5:
                changes["up"].append({"id": it["id"], "name": it["name"], "delta": it["trend"]})
            elif it["trend"] <= -5:
                changes["down"].append({"id": it["id"], "name": it["name"], "delta": it["trend"]})
        for pid, prev in snap_prev.items():
            gone = pid not in cur_ids          # 전월 식당은 항상 재수집 대상 → 목록에서 빠졌다면 영업 중 목록에서 사라짐(폐업·휴업 신고)
            if gone or snapshot.get(pid, {}).get("status") == "closed_suspected":
                changes["closed"].append({"id": pid, "name": prev.get("name")})
    changes["counts"] = {k: len(changes[k]) for k in ("new", "up", "down", "closed")}

    # 후기 부족(미개척)은 화면에서 뺀다 — state 에는 남아 있어 후기가 쌓이면 다음 달 자동 노출
    n_unexplored = sum(1 for x in items if x["status"] == "unexplored")
    if (cfg.get("display") or {}).get("hide_unexplored"):
        items = [x for x in items if x["status"] != "unexplored"]
        keep = {x["id"] for x in items}
        for k in ("new", "up", "down"):
            changes[k] = [c for c in changes[k] if c["id"] in keep]
        changes["counts"] = {k: len(changes[k]) for k in ("new", "up", "down", "closed")}

    # ── 5. 메타 · 검증 · 저장 ───────────────────────────────
    out = {
        "meta": {
            "schema_version": SCHEMA_VERSION, "generated_at": now_kst().isoformat(timespec="seconds"), "month": month,
            "anchor": col["anchor"], "budget": cfg["budget"],
            "zones": [{"id": z["id"], "label": z["label"], "max_drive_min": z["max_drive_min"]} for z in cfg["zones"]],
            "grades": cfg["grades"], "party": cfg.get("party") or {}, "policy": {k: v for k, v in (cfg.get("policy") or {}).items() if k != "signer"} or None,   # 서명자 이름은 싣지 않음 "flag_labels": scoring.FLAG_LABELS,
            "stats": {"total": len(items), "graded": sum(1 for x in items if x["score"]["grade"] is not None),
                      "unexplored": n_unexplored,
                      "new_this_month": changes["counts"]["new"],
                      "staff_reviews_used": sum(len(v) for v in st_reviews.values())},
            "sources": ([f"직접 조사({curated_month}, 공개 웹 페이지 요약)"] if used_curated else [])
                       + ([] if col.get("mode") == "curated" else ["공공데이터포털 일반음식점 인허가 정보", "Tavily 웹 본문(요약만 저장)"])
                       + (["현장 임직원 리뷰"] if staff.get("reviews") else []),
            "notice": "샘플 데이터 — 실존 업소·실제 후기가 아닙니다." if mock else (
                f"1차판 — {curated_month} 직접 조사 기준. 가격·영업시간은 방문 전 확인하세요." if col.get("mode") == "curated" else ""),
        },
        "restaurants": items,
    }
    golf = build_golf(cfg, items)
    if golf:
        out["golf"] = golf
    schema = read_json(SCRIPTS / "schema" / "restaurants.schema.json")
    jsonschema.validate(out, schema)

    it = cfg["encryption"]["pbkdf2_iterations"]
    write_json(DATA / "restaurants.enc.json", encrypt_json(out, code, it), compact=True)
    write_json(DATA / "changes.enc.json", encrypt_json(changes, code, it), compact=True)
    state.update(prev_snapshot=snap_prev, snapshot=snapshot, month=month, mock=bool(mock),
                 llm_cache={h: cache[h] for h in used_hashes if h in cache})
    save_state(state, code, it)
    write_json(DATA / "public_meta.json", {"schema_version": SCHEMA_VERSION, "updated_at": out["meta"]["generated_at"],
                                           "month": month, "count": len(items), "sample": bool(mock)})
    if args.plain:
        write_json(RAW / "restaurants.plain.json", out)
        write_json(RAW / "changes.plain.json", changes)
    log.info("완료: 노출 %d곳 (별점 %d · 미개척 %d) / 변화 %s / API 호출 %s",
             len(items), out["meta"]["stats"]["graded"], out["meta"]["stats"]["unexplored"], changes["counts"], http.calls)


def _cid(pid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", pid)[:64]


def _group(rows: list[dict], key: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(str(r.get(key, "")), []).append(r)
    return out


if __name__ == "__main__":
    main()
