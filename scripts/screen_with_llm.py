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
from sources import staff_firebase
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


def _hhmm(v) -> str | None:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(v or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h == 24 and mi == 0:
        return "24:00"                                   # 자정 마감
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


def clean_hours(h: dict) -> dict:
    """영업시간 정리 — '15:00~17:00'·'일요일'·'일요일·공휴일' 같은 표기도 살린다.
    closed 는 매주 쉬는 요일 글자만(예: '일', '월화'), '1·3주'처럼 격주·공휴일·명절만 쉬는 경우는 비움."""
    bt = re.match(r"^\s*(\d{1,2}:\d{2})\s*[-~]\s*(\d{1,2}:\d{2})", str(h.get("break_time") or ""))
    cl = str(h.get("closed") or "")
    days = "" if (not cl or "무휴" in cl or re.search(r"\d\s*[·,.]?\s*\d?\s*주", cl)) else \
        "".join(dict.fromkeys(re.findall(r"([월화수목금토일])(?=요일|$|[·,/\s])", cl)))
    out = {"lunch_open": _hhmm(h.get("lunch_open")) if _hhmm(h.get("lunch_open")) != "24:00" else None,
           "break_time": f"{_hhmm(bt.group(1))}-{_hhmm(bt.group(2))}" if bt and _hhmm(bt.group(1)) and _hhmm(bt.group(2)) else None,
           "closed": days or None}
    for k in ("close", "last_order"):                     # 저녁 혼밥 판정용 (평일 기준)
        v = _hhmm(h.get(k))
        if v:
            out[k] = v
    if isinstance(h.get("dinner"), bool):
        out["dinner"] = h["dinner"]
    return out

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


WS_MARK = "[[WEB_SEARCH]]\n"


def ws_tool(llm_cfg: dict) -> dict:
    """Claude 서버 측 웹 검색 도구 정의 (검색 1회당 과금, 결과는 입력 토큰으로 계산)."""
    ws = llm_cfg.get("web_search") or {}
    t = {"type": ws.get("tool") or "web_search_20250305", "name": "web_search", "max_uses": int(ws.get("max_uses") or 3),
         "user_location": {"type": "approximate", "city": "Hanam", "region": "Gyeonggi-do", "country": "KR",
                           "timezone": "Asia/Seoul"}}
    if ws.get("blocked_domains"):
        t["blocked_domains"] = list(ws["blocked_domains"])
    return t


def _norm_url(u: str) -> str:
    u = str(u or "").strip()
    u = u.split("#", 1)[0]
    return u.rstrip("/")


def _search_sources(content: list) -> list[dict]:
    """응답 안의 웹 검색 결과·인용 URL 목록 (원문은 저장하지 않고 주소·날짜만)."""
    seen, out = set(), []
    def add(url, age):
        n = _norm_url(url)
        if n and n not in seen:
            seen.add(n)
            out.append({"url": n, "page_age": str(age or "")[:40]})
    def walk(x):
        if isinstance(x, dict):
            if x.get("type") in ("web_search_result", "web_search_result_location") and x.get("url"):
                add(x["url"], x.get("page_age"))
            for v in x.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(content)
    return out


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
        tools = [TOOL]
        max_tokens = self.cfg["max_tokens"]
        if packet.startswith(WS_MARK):                # 근거가 없는 식당: Claude가 웹 검색으로 직접 찾고 바로 채점
            packet = packet[len(WS_MARK):]
            tools = [ws_tool(self.cfg), TOOL]
            max_tokens = int((self.cfg.get("web_search") or {}).get("max_tokens") or max(max_tokens, 4000))
        return {"model": self.cfg["model"], "max_tokens": max_tokens, "system": self.system,
                # Sonnet 5.5 등 최신 모델은 도구 강제 지정(tool_choice: tool/any)을 지원하지 않음 → auto + 지시문으로 도구 사용 유도
                "tools": tools, "tool_choice": {"type": "auto"},
                "messages": [{"role": "user", "content": packet}]}

    @staticmethod
    def parse(message: dict, extra_content: list | None = None) -> dict | None:
        r = Claude._parse(message)
        if isinstance(r, dict):
            srcs = _search_sources((extra_content or []) + ((message or {}).get("content") or []))
            if srcs:
                r = dict(r, _sources=srcs)
        return r

    @staticmethod
    def _parse(message: dict) -> dict | None:
        texts = []
        for block in (message or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == TOOL["name"]:
                return block.get("input")
            if block.get("type") == "text":
                texts.append(block.get("text") or "")
        # 도구 대신 글로 JSON을 낸 경우 대비
        raw = "\n".join(texts)
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
        return None

    def run(self, items: dict[str, str]) -> dict[str, dict | None]:
        if not items:
            return {}
        out: dict[str, dict | None] = {}
        mode = self.cfg.get("use_batch_api")
        # after_first: 이 모델로 처음 채점하는 달(캐시 0건)은 즉시 결과를 받는 일반 호출, 이후 달부터 Batch(반값)
        use_batch = mode is True or (mode == "after_first" and not getattr(self, "first_ai", False))
        log.info("LLM 호출 방식: %s (%d곳)", "Batch" if use_batch and len(items) > 1 else "일반", len(items))
        if use_batch and len(items) > 1:
            try:
                out = self.run_batch(items)
            except Exception as e:
                log.warning("배치 처리 실패 → 일반 호출로 전환: %s", e)
        rest = {k: v for k, v in items.items() if out.get(k) is None}
        if rest:
            out.update(self.run_sync(rest))
        return out

    def _one(self, packet: str) -> dict | None:
        body = self.params(packet)
        msg = self.http.post_json(f"{API}/messages", "anthropic", headers=self.h, json=body, timeout=300)
        prior: list = []
        for _ in range(3):                    # 긴 검색은 pause_turn 으로 멈출 수 있음 → 받은 내용을 그대로 돌려보내 이어가기
            if msg.get("stop_reason") != "pause_turn":
                break
            prior += msg.get("content") or []
            body = dict(body, messages=body["messages"] + [{"role": "assistant", "content": msg.get("content") or []}])
            msg = self.http.post_json(f"{API}/messages", "anthropic", headers=self.h, json=body, timeout=300)
        u = (msg.get("usage") or {}).get("server_tool_use") or {}
        self.searches = getattr(self, "searches", 0) + int(u.get("web_search_requests") or 0)
        return self.parse(msg, prior)

    def run_sync(self, items: dict[str, str]) -> dict[str, dict | None]:
        out: dict[str, dict | None] = {}
        todo = list(items.items())
        # 앞의 몇 건은 순서대로: 요청 형식·키·모델 오류(HTTP 400/401/403/404)가 처음부터 연속되면 즉시 중단
        bad = 0
        while todo and bad < 3:
            cid, packet = todo[0]
            try:
                out[cid] = self._one(packet)
                todo.pop(0)
                break
            except Exception as e:
                todo.pop(0)
                log.warning("LLM 실패(%s): %s", cid, e)
                out[cid] = None
                if not re.search(r"HTTP (400|401|403|404)", str(e)):
                    break
                bad += 1
        if bad >= 3:
            raise SystemExit("Claude API 호출이 설정 오류로 계속 실패해 중단합니다(사이트는 변경하지 않음).")
        workers = max(1, int((self.cfg.get("web_search") or {}).get("concurrency") or 1))
        done = len(out)
        def job(kv):
            cid, packet = kv
            try:
                return cid, self._one(packet)
            except Exception as e:
                log.warning("LLM 실패(%s): %s", cid, e)
                return cid, None
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for cid, r in ex.map(job, todo):
                out[cid] = r
                done += 1
                if done % 20 == 0:
                    log.info("  LLM 일반 호출 %d/%d (웹 검색 누적 %d회)", done, len(items), getattr(self, "searches", 0))
        if getattr(self, "searches", 0):
            log.info("Claude 웹 검색 사용: %d회 (약 $%.2f, 토큰 요금 별도)", self.searches, self.searches * 0.01)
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
def _refs(web: list[dict], ads: set) -> list[dict]:
    """근거 출처 — 같은 사이트는 한 번만, 최대 8곳 (화면 '근거 내역')."""
    out, seen = [], set()
    for w in web:
        d = w.get("domain") or ""
        if not d or d in seen:
            continue
        seen.add(d)
        out.append({"domain": d, "url": w.get("url") or "", "date": w.get("date"), "ad": w["sid"] in ads})
    return out[:8]


def build_search_packet(p: dict, staff_reviews: list[dict], today: str, llm_cfg: dict) -> str:
    """근거가 없는 식당: 공공 인허가 정보만 주고 Claude가 웹 검색으로 직접 찾아 채점."""
    ws = llm_cfg.get("web_search") or {}
    m = int(today[5:7])
    period = f"{today[:4]}-{(m - 1) // int(ws.get('refresh_months') or 6) + 1}"   # 같은 기간 안에는 캐시 재사용(재검색 안 함)
    lines = [f"기준일: {today}", f"재검색 구간: {period}", f"식당: {p['name']}"]
    if p.get("reg_name") and p["reg_name"] != p["name"]:
        lines.append(f"인허가 상호: {p['reg_name']}")
    lines += [f"분류: {p['category']['full']}", f"주소: {p.get('address') or '-'}",
              f"위치: {p.get('dong') or '하남'} (현장에서 차량 약 {round(p['access']['drive_min'])}분)"]
    if p.get("phone"):
        lines.append(f"전화: {p['phone']}")
    lines += ["",
              "[이번 패킷의 근거 규칙 — 위 '패킷 안의 근거만' 원칙의 예외]",
              f"이 식당은 수집된 웹 근거가 없다. web_search 도구로 최대 {int(ws.get('max_uses') or 3)}번 직접 찾아본 결과를 근거로 쓴다.",
              "- 검색어 예: '식당명 하남 동이름', '식당명 메뉴 가격', '식당명 주차'. 주소·상호가 맞는 같은 가게만 쓴다(다른 지점·동명 식당 제외).",
              "- 근거 번호 대신 실제로 읽은 페이지의 URL을 src_ids·ad_sources에 그대로 적는다. 검색 결과에 없던 URL은 쓰지 않는다.",
              "- 지도 앱 별점·리뷰 수만 있는 페이지는 맛 근거로 쓰지 않는다. 체험단·협찬 글은 ad_sources에 넣는다.",
              "- 믿을 만한 근거를 못 찾으면 추측하지 말고 빈 배열·null·confidence low 로 기록한다.",
              "- 마지막에 반드시 record_assessment 도구를 한 번 호출한다."]
    if staff_reviews:
        lines.append("[직원 근거 — 신뢰도 3배]")
        for i, r in enumerate(staff_reviews[:10], 1):
            lines.append(f"S{i}: ★{r.get('rating')} {r.get('tags') or ''} / {r.get('comment') or ''}")
    return WS_MARK + "\n".join(lines)


def search_web(raw: dict | None) -> tuple[list[dict], dict | None]:
    """웹 검색 판정의 URL 근거 → W1.. 근거 목록으로 바꾸고 src_ids 를 번호로 치환.
    판정이 실제로 인용한(검색 결과에 있던) 페이지만 근거로 센다."""
    if not isinstance(raw, dict) or not raw.get("_sources"):
        return [], raw
    known = {x["url"]: x for x in raw["_sources"]}
    def find(u: str) -> str | None:
        n = _norm_url(u)
        if n in known:
            return n
        for k in known:                                   # 쿼리스트링·끝부분만 다른 경우
            if n and (k.startswith(n) or n.startswith(k)) and min(len(n), len(k)) > 12:
                return k
        return None
    order: list[str] = []
    def ids(lst):
        res = []
        for u in lst or []:
            k = find(u) if isinstance(u, str) else None
            if k:
                if k not in order:
                    order.append(k)
                res.append(f"W{order.index(k) + 1}")
        return res
    a = json.loads(json.dumps({k: v for k, v in raw.items() if k != "_sources"}))
    for x in a.get("prices") or []:
        x["src_ids"] = ids(x.get("src_ids"))
    for key in ("parking", "taste"):
        if isinstance(a.get(key), dict):
            a[key]["src_ids"] = ids(a[key].get("src_ids"))
    for key in ("tips", "flags"):
        for x in a.get(key) or []:
            if isinstance(x, dict):
                x["src_ids"] = ids(x.get("src_ids"))
    a["ad_sources"] = ids(a.get("ad_sources"))
    ads = set(a["ad_sources"])
    web = []
    for i, k in enumerate(order, 1):
        dom = urllib.parse.urlparse(k).netloc.lower().removeprefix("www.").removeprefix("m.")
        web.append({"sid": f"W{i}", "url": k, "domain": dom, "date": _age_month(known[k].get("page_age")),
                    "ad": f"W{i}" in ads, "own": False, "excerpt": ""})
    return web, a


def _age_month(s: str) -> str:
    s = str(s or "")
    m = re.search(r"(20\d\d)[-./](\d{1,2})", s)
    if m:
        return f"{m[1]}-{int(m[2]):02d}"
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]
    m = re.search(r"([A-Za-z]+)\s+\d{1,2},\s*(20\d\d)", s)
    if m and m[1].lower() in months:
        return f"{m[2]}-{months.index(m[1].lower()) + 1:02d}"
    m = re.search(r"(20\d\d)", s)
    return m[1] if m else ""


def build_packet(p: dict, staff_reviews: list[dict], today: str, llm_cfg: dict | None = None) -> str | None:
    web = p.get("web") or []
    if not web and p.get("search") and llm_cfg and llm_cfg.get("enabled", True) is not False:
        return build_search_packet(p, staff_reviews, today, llm_cfg)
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
    out["hours"] = clean_hours(a.get("hours") or {})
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

def build_golf(cfg: dict, items: list | None = None, staff_reviews: dict | None = None) -> dict | None:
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
    from common import home_points
    homes = [{"lat": a, "lng": b} for a, b in home_points(cfg)] or [station]
    home_walk = lambda geo: min(walk(h, geo) for h in homes)          # 가장 가까운 숙소에서 도보 분
    hc = {"lat": sum(h["lat"] for h in homes) / len(homes), "lng": sum(h["lng"] for h in homes) / len(homes)}

    def home_drive(geo: dict) -> int:
        """숙소 → 목적지 차량 분 추정: 도로 = 직선 1.3배, 시내 10km 35km/h · 그 뒤 70km/h, 주차 3분."""
        road = km(hc, geo) * 1.3
        return round(min(road, 10) / 35 * 60 + max(0.0, road - 10) / 70 * 60 + 3)
    grade_of = lambda t, ok_s=True: 3 if t >= 85 and ok_s else 2 if t >= 75 else 1 if t >= 65 else 0
    clamp = lambda v, lo, hi: max(lo, min(hi, v))


    def int_split(vals: list, total: int) -> list:
        """소수 점수들을 합이 total 이 되는 정수로 (큰 나머지 순으로 1점씩)"""
        base = [int(v) for v in vals]
        rest = total - sum(base)
        order = sorted(range(len(vals)), key=lambda i: -(vals[i] - int(vals[i])))
        if rest < 0:
            order = sorted(range(len(vals)), key=lambda i: (vals[i] - int(vals[i])))
        for i in order[:abs(rest)]:
            base[i] += 1 if rest > 0 else -1
        return base

    def why_table(groups: list) -> tuple:
        """groups = [(이름, 만점, [(항목, 점수(소수), 만점, 근거), ...]), ...] → 정수 합계·정수 근거표"""
        cat_f = [sum(it[1] for it in items) for _, _, items in groups]
        total = round(sum(cat_f))
        cat_i = int_split(cat_f, total)
        out = []
        for (name, mx, items), ci in zip(groups, cat_i):
            sub = int_split([it[1] for it in items], ci)
            out.append({"name": name, "pt": ci, "max": mx,
                        "items": [{"label": it[0], "pt": si, "max": it[2], "ev": it[3]} for it, si in zip(items, sub)]})
        return total, out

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
        hours = str(x.get("hours") or "")
        if late_open(hours):
            f.add("새벽")
        has = lambda k: 1.0 if k in f else 0.0 if (full or k in no) else 0.5
        st = lambda k: "있음" if k in f else ("없음(공식 정보)" if k in no else "없음(시설 목록 전체 확인)") if (full or k in no) else "미확인 → 절반 인정"
        brand, system = str(x.get("brand") or ""), str(x.get("system") or "")
        gen = next((v for k, v in SYSTEM_PTS if k in system), None) if system else None
        gen_ev = f"{system}" if gen is not None else ""
        if gen is None:
            gen = next((v for k, v in BRAND_PTS if k in brand), 5)
            gen_ev = f"{brand or '브랜드 미상'} (기종 미공개 → 브랜드 기준)"
        prac = max(has("퍼팅연습"), has("샌드연습"))
        prac_ev = "있음" if prac == 1 else "없음" if prac == 0 else "미확인 → 절반 인정"
        rooms = x.get("rooms") or 0
        room_pt = 1.0 if rooms >= 6 else 0.5 if not rooms else 0.0
        bare = max(has("장비보관"), has("의류대여"))
        walk_pt = clamp(14 - 0.7 * max(0, o["walk_min"] - 5), 2, 14)
        pr = o.get("price")
        val = 7.5 if not pr else clamp(15 - (pr["amount"] - 14000) / 14000 * 12, 3, 15)
        adj = (sc * n + 9.3 * 50) / (n + 50)
        rep = clamp((adj - 9.0) / 0.9, 0, 1) * 25
        pk_n = x.get("parking_n")
        groups = [
            ("장비", 25, [("기종", gen, 10, gen_ev),
                         ("무빙플레이트(경사 라이)", 6 * has("무빙"), 6, st("무빙")),
                         ("바닥스크린(퍼팅 라인)", 4 * has("바닥스크린"), 4, st("바닥스크린")),
                         ("좌타석", 2 * has("왼손"), 2, st("왼손")),
                         ("퍼팅·샌드 연습", 3 * prac, 3, prac_ev)]),
            ("단체·2차", 15, [("단체실", 7 * has("단체실"), 7, st("단체실")),
                             ("새벽영업(01시 이후)", 4 * has("새벽"), 4, hours or "영업시간 미확인"),
                             ("빈손 이용(장비보관·의류대여)", 2 * bare, 2, "있음" if bare == 1 else "없음" if bare == 0 else "미확인 → 절반 인정"),
                             ("룸 6개 이상", 2 * room_pt, 2, f"룸 {rooms}개" if rooms else "룸 수 미확인 → 절반 인정")]),
            ("접근", 20, [("미사역 도보", walk_pt, 14, f"도보 {o['walk_min']}분 (5분 안 만점, 1분마다 -0.7)"),
                         ("주차", 6 * has("주차"), 6, (f"주차 {pk_n}대" if pk_n else st("주차")))]),
            ("가격", 15, [("18홀 1인 요금", val, 15, (f"{pr['amount']:,}원 · {pr['src']} (1.4만원 만점 · 2.8만원 3점)" if pr else "요금 미공개 → 절반 인정"))]),
            ("평판", 25, [("평점 × 후기 수 보정", rep, 25, (f"평점 {sc} · 후기 {n:,}건 → 보정 {adj:.1f} (9.0 이하 0점 · 9.9 이상 만점)" if n else "평점 정보 없음 → 0점, 등급 보류"))]),
        ]
        t, why = why_table(groups)
        grp = sum(it[1] for it in groups[1][2])
        p_f = [grp / 15 * 40, walk_pt / 14 * 30, val / 15 * 15, rep / 25 * 15]
        party = round(sum(p_f))
        party_i = int_split(p_f, party)
        known = sorted(f, key=lambda k: FEAT_ORDER.index(k) if k in FEAT_ORDER else 99)
        g = grade_of(t, n >= 300) if n else None
        rule = ("평점 정보가 없어 등급 보류" if not n else
                f"S는 85점 이상이면서 후기 300건 이상 — 후기 {n:,}건이라 A까지" if t >= 85 and n < 300 else
                "S 85점 이상(후기 300건 이상) · A 75 · B 65 · 그 아래 C")
        return {"total": t, "grade": g, "party": party,
                "party_why": [{"label": "단체·새벽", "pt": party_i[0], "max": 40}, {"label": "도보", "pt": party_i[1], "max": 30},
                              {"label": "가격", "pt": party_i[2], "max": 15}, {"label": "평판", "pt": party_i[3], "max": 15}],
                "parts": {w["name"]: w["pt"] for w in why}, "why": why, "rule": rule,
                "rating": {"score": sc, "n": n} if n else None, "feats": known, "feats_full": full}

    def cc_score(o: dict, x: dict) -> dict:
        typ = str(x.get("type") or "")
        holes = x.get("holes") or 0
        eats = o.get("eats") or []
        GL = {3: "S", 2: "A", 1: "B", 0: "C"}
        e_items = []
        for e in eats:
            v = (6 if e["grade"] >= 2 else 3 if e["grade"] == 1 else 1) * (1 if e["from_cc_km"] <= 10 else 0.6)
            e_items.append([f"{e['name']} ({GL.get(e['grade'], '-')})", v, 6, f"골프장에서 {e['from_cc_km']}km · S·A 6 · B 3 · C 1" + (" · 10km 넘으면 60%" if e["from_cc_km"] > 10 else "")])
        tot_e = sum(i[1] for i in e_items)
        if tot_e > 20:
            e_items = [[a, b * 20 / tot_e, c, d] for a, b, c, d in e_items]
        groups = [
            ("접근", 40, [("미사역에서 차로", clamp(40 - 1.5 * max(0, o["drive_min"] - 15), 10, 40), 40, f"약 {o['drive_min']}분 추정 (15분 안 만점, 1분마다 -1.5)")]),
            ("비회원 이용", 25, [("운영 방식", {"대중제": 25, "반회원제": 20, "회원제": 8}.get(typ, 12), 25, f"{typ or '미확인'} (대중제 25 · 반회원제 20 · 회원제 8)")]),
            ("규모", 15, [("홀 수", 15 if holes >= 18 else 8, 15, f"{holes}홀 (18홀 이상 만점)" if holes else "미확인")]),
            ("맛집 동선", 20, [tuple(i) for i in e_items] or [("근처 맛집", 0, 20, "골프장 근처·돌아오는 길에 채점된 집 없음")]),
        ]
        t, why = why_table(groups)
        return {"total": t, "grade": grade_of(t), "parts": {w["name"]: w["pt"] for w in why}, "why": why,
                "rule": "S 85점 이상 · A 75 · B 65 · 그 아래 C · 그린피·코스 평판은 넣지 않음"}

    # 라운딩 뒤 식사 — config/golf.yml after_round 기준(동선 추천 픽)
    AR = g.get("after_round") or {}
    AR_PREF = [(re.compile(str(p["kw"])), float(p["pt"]), str(p.get("why") or "")) for p in AR.get("prefer") or []]
    AR_AVOID = re.compile(str(AR["avoid"])) if AR.get("avoid") else None
    PARK_PT = {"전용무료": 10, "건물": 9, "전용유료": 8, "공영": 7, "노상": 4, "미확인": 5, "없음": 0}
    LOC = AR.get("local") or {}
    LOC_SIG = re.compile(str(LOC.get("signal_kw") or "노포|현지인|원조"))

    def local_items(r: dict) -> list:
        """여기서만 먹을 수 있는 집 — 상호의 'OO점'(체인 지점) 여부 + 후기 요약의 현지 근거"""
        nm = r["name"].strip()
        m = re.search(r"(\S*점)\s*$", nm)
        if m and m.group(1).endswith("본점"):
            st, pt = "본점(원조 매장)", float(LOC.get("flagship", 8))
        elif m and not m.group(1).endswith("전문점"):
            st, pt = f"체인 지점({m.group(1)})", float(LOC.get("branch", 0))
        else:
            st, pt = "단독 매장(지점 표기 없음)", float(LOC.get("single", 10))
        f = r.get("facts") or {}
        texts = (f.get("pros") or []) + (f.get("keywords") or []) + [t.get("text", "") if isinstance(t, dict) else str(t) for t in r.get("tips") or []]
        sig = next((t for t in texts if LOC_SIG.search(t)), None)
        return [("매장 형태", pt, int(LOC.get("single", 10)), st),
                ("현지 근거", float(LOC.get("signal_pt", 5)) if sig else 0.0, int(LOC.get("signal_pt", 5)), f"후기 요약: {sig}" if sig else "노포·현지인 언급 없음")]

    def boss_picks(geo: dict, n: int = int(AR.get("count") or 5)) -> list:
        if not AR_PREF:
            return []
        base = km(geo, station)
        out = []
        for r in pool:
            cat = " ".join(filter(None, [r["category"].get("main"), r["category"].get("sub")]))
            blob = cat + " " + " ".join((r.get("facts") or {}).get("keywords") or [])     # 업종·대표 키워드로만 판정
            if AR_AVOID and AR_AVOID.search(cat):
                continue
            hit = max(((pt, why, rx) for rx, pt, why in AR_PREF if rx.search(blob)), default=None,
                      key=lambda h: (bool(h[2].search(cat)), h[0]))       # 업종으로 맞으면 우선
            if not hit:
                continue
            near = km(geo, r["geo"])
            d = near + km(r["geo"], station) - base
            if not (near <= 8.0 or d <= 3.0):
                continue
            pt_menu, why_menu, rx = hit
            mains = sorted([m for m in r.get("menu") or [] if m.get("kind") == "main" and m.get("price")
                            and not re.search(r"냉면|국수|공기|라면|사리|추가|어린이", m["name"])],
                           key=lambda m: ((m.get("serves") or 1) > 1, -m["price"]))
            share = sorted([m for m in mains if (m.get("serves") or 1) >= 2], key=lambda m: (abs((m.get("serves") or 1) - 3), -m["price"]))
            dish = (next((m for m in share if rx.search(m["name"])), None)          # 취향 맞는 나눠 먹는 메뉴
                    or (share[0] if share else None)                                # 그 집 나눠 먹는 대표 메뉴
                    or next((m for m in mains if rx.search(m["name"])), None))      # 1인 메뉴
            team = (r.get("party") or {}).get("team") or {}
            tp = (team.get("parts") or r["score"]["parts"])
            taste = float((tp.get("taste") or {}).get("pt") or 0)
            seat = float((tp.get("seat") or {}).get("pt", 10))
            ptype = (r.get("parking") or {}).get("type") or "미확인"
            route = clamp(15 - 1.5 * near - 2 * d, 0, 15)
            groups = [("맛", 25, [("맛 점수", taste * 25 / 30, 25, f"맛 {int(taste)}/30 → 25점 만점 환산")]),
                      ("메뉴", 20, [("메뉴 취향", pt_menu, 20, why_menu + (f" · {dish['name']}" if dish else ""))]),
                      ("여기서만", 15, local_items(r)),
                      ("자리", 15, [("좌석·룸", seat * 15 / 20, 15, f"팀 회식 좌석 {int(seat)}/20 → 15점 만점 환산")]),
                      ("주차", 10, [("주차", PARK_PT.get(ptype, 5), 10, ptype)]),
                      ("동선", 15, [("골프장→미사역 길", route, 15, f"골프장 {near:.1f}km · 우회 {max(0, d):.1f}km")])]
            t, why = why_table(groups)
            out.append({"id": r["id"], "name": r["name"], "cat": r["category"].get("sub") or r["category"]["main"],
                        "grade": r["score"]["grade"], "total": t, "why": why, "tag": why_menu,
                        "dish": {"name": dish["name"], "price": dish.get("price"), "serves": dish.get("serves") or 1} if dish else None,
                        "from_cc_km": round(near, 1), "detour_km": round(max(0, d), 1), "parking": ptype})
        out.sort(key=lambda e: -e["total"])
        return out[:n]

    def place(x: dict, kind: str) -> dict | None:
        geo = x.get("geo") or {}
        if not (geo.get("lat") and geo.get("lng")):
            return None
        geo = {"lat": float(geo["lat"]), "lng": float(geo["lng"])}
        d = km(station, geo)
        o = {"name": x["name"], "kind": kind, "q": x.get("q") or None, "address": x.get("address") or x.get("area"),
             "geo": geo, "km": round(d, 1)}
        for k in ("brand", "hours", "rooms", "bays", "holes", "area", "type", "feats", "system", "parking_n", "spec_src",
                  "price_table", "solo", "group_max", "closed_hint", "kind_detail", "facility", "practice", "parking"):
            if x.get(k) is not None:
                o[k] = x[k]
        if kind == "cc":
            o["_src"] = x                               # 상황별 점수(그린피·예약)용 원본 — golf_modes 에서 지움
            road = d * 1.3                              # 도로 거리 ≈ 직선 1.3배
            o["drive_min"] = round(min(road, 10) / 35 * 60 + max(0.0, road - 10) / 70 * 60)   # 시내 10km 35km/h · 그 뒤 고속도로 70km/h 추정
            o["eats"] = eats_route(geo)
            o["score"] = cc_score(o, x)
            o["boss"] = boss_picks(geo)
        else:
            o["walk_min"] = round(d * 1000 * rf / speed)
            o["price"] = price(x.get("price"))
            if kind == "range" and isinstance(x.get("price"), dict):
                o["rprice"] = {k: v for k, v in x["price"].items() if v}      # 연습장 요금(1시간·1회·월)
            o["eats"] = eats_walk(geo)
            if kind == "screen":
                o["score"] = screen_score(o, x)
        return o

    rank = lambda o: (o["score"]["grade"] is None, -o["score"]["total"], o.get("walk_min", 0))
    scr = sorted(filter(None, (place(x, "screen") for x in g.get("screens") or [])), key=rank)
    rng = sorted(filter(None, (place(x, "range") for x in g.get("ranges") or [])), key=lambda o: o["walk_min"])
    # 공공데이터 골프장 인허가로 반경 안 골프장 자동 추가 (DATA_GO_KR_KEY 있을 때, 실패해도 설정 목록은 유지)
    cc_src = list(g.get("ccs") or [])
    auto = g.get("auto_cc") or {}
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if auto.get("radius_km") and key:
        try:
            from sources.public_data import public_golf_courses
            norm = lambda n: re.sub(r"\s|\(.*?\)|컨트리클럽|골프클럽|골프장|CC|GC|C\.C|G\.C|씨씨|㈜|\(주\)|주식회사", "", str(n)).lower()
            have = {norm(x["name"]) for x in cc_src}
            skip = re.compile(str(auto.get("exclude") or "파크골프|연습|퍼블릭9|스크린"))
            added = 0
            for c in public_golf_courses(key, Http(min_interval=0.2)):
                d = km(station, {"lat": c["lat"], "lng": c["lng"]})
                n = norm(c["name"])
                if d > float(auto["radius_km"]) or not n or skip.search(c["name"]) or any(n in h or h in n for h in have):
                    continue
                have.add(n); added += 1
                area = " ".join((c["road"] or c["lot"]).split()[1:3])
                cc_src.append({"name": c["name"], "area": area, "geo": {"lat": c["lat"], "lng": c["lng"], "src": "공공데이터 골프장 인허가"},
                               "holes": c.get("holes"), "type": c.get("type"), "auto": True})
            log.info("골프장 인허가 자동 추가 %d곳 (반경 %skm)", added, auto["radius_km"])
        except Exception as e:                                    # noqa: BLE001 — 골프는 부가 기능, 실패해도 갱신은 계속
            log.warning("골프장 인허가 조회 실패 — 설정 목록만 사용: %s", e)
    ccs = sorted(filter(None, (place(x, "cc") for x in cc_src)), key=rank)
    for i, o in enumerate(scr):
        o["rank"] = i + 1
    for i, o in enumerate(ccs):
        o["rank"] = i + 1
    if not (scr or rng or ccs):
        return None
    out = {"screens": scr, "ranges": rng, "ccs": ccs}
    import golf_modes
    golf_modes.add_modes(out, why_table, staff_reviews or {}, home_walk, home_drive)
    return {"month": str(g.get("month") or ""), "price_note": g.get("price_note") or "",
            "station": {"label": hs.get("label") or "미사역", **station},
            "screens": scr, "ranges": rng, "ccs": ccs,
            "after_round_label": str(AR.get("label") or "라운딩 후 추천"),
            "after_round_rule": "맛 25 · 메뉴 20 · 여기서만 15 · 자리 15 · 주차 10 · 동선 15"}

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
    for p in col["places"]:                      # 공공데이터 id(p:…)로 남긴 직원 글을 조사 id(c:…) 식당으로 옮김
        alias = f"p:{p.get('src_id')}" if p.get("src_id") else None
        if alias and alias != p["id"]:
            for d in (st_reviews, st_prices, st_corr):
                if alias in d:
                    d[p["id"]] = d.get(p["id"], []) + d.pop(alias)

    # ── 1. 패킷 · 캐시 확인 ─────────────────────────────────
    cache: dict = state.get("llm_cache") or {}
    packets: dict[str, tuple[str, str]] = {}
    for p in col["places"]:
        pk = build_packet(p, st_reviews.get(p["id"], []), today, cfg["llm"])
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
    elif need and cfg["llm"].get("enabled", True) is False:
        log.info("AI 채점 일시 중지(site.yml llm.enabled: false) — %d곳은 직접 조사 평가·규칙 점수로 처리", len(need))
        results = {}
        need = {}
    elif need:
        llm = Claude(os.environ.get("ANTHROPIC_API_KEY", ""), http, cfg, system)
        llm.first_ai = not any(h in cache for h, _ in packets.values())   # 현재 모델·프롬프트로 채점된 결과가 하나도 없음 = 첫 실행
        results = llm.run(need)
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
    if need and failed > len(need) * 0.5:
        col["discovery_seeded"] = False                 # AI 판정이 대부분 실패한 달은 '첫 발굴 완료'로 치지 않음

    curated_month = next((str(p["curated"].get("checked") or "") for p in col["places"] if p.get("curated")), "")
    curated_month = curated_month.replace("-", ".")
    # ── 3. 합산 ────────────────────────────────────────────
    items, snapshot, used_hashes = [], {}, set()
    used_curated = 0
    for p in col["places"]:
        h = packets.get(p["id"], (None, None))[0]
        if h:
            used_hashes.add(h)
        raw = cache.get(h) if h else None
        if p.get("search") and not p.get("web"):
            p["web"], raw = search_web(raw)                   # 웹 검색 판정: 인용 URL → W 근거
        web = p.get("web") or []
        valid = {w["sid"] for w in web} | {f"S{i}" for i in range(1, len(st_reviews.get(p["id"], [])) + 1)}
        a = sanitize(raw, valid) if h else None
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
        p["_n_domains"] = len({w.get("domain") or w["sid"] for w in web if w["sid"] not in ads})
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
            "refs": _refs(web, ads),
            "status": ev["status"], "trend": trend, "est_lunch_min": ev["est_lunch_min"], "first_seen": p.get("first_seen"),
            "dinner": ev.get("dinner"),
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
    hide = (cfg.get("display") or {}).get("hide_unexplored")
    near_m = int((cfg.get("selection") or {}).get("license_all_within_m") or 0)
    curated_ids = {p["id"] for p in col["places"] if p.get("curated")}   # 직접 조사한 집은 근거가 적어도 남김(별점 없음)
    if hide == "except_near":         # 현장 반경 안은 근거가 없어도 남김 → 전수 목록, 별점 없음
        items = [x for x in items if x["status"] != "unexplored" or x["id"] in curated_ids
                 or (x["access"]["dist_m"] <= near_m if near_m else x["access"]["zone"] == 1)]
    elif hide:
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
            "grades": cfg["grades"], "party": cfg.get("party") or {},
            "staff_api": (os.environ.get("GAS_URL", "").strip() or None) if (cfg["sources"].get("staff_sheet") and not mock) else None,
            "staff_fb": staff_firebase.meta_for_app(cfg, code, bool(mock)),
            "conf_levels": {"high": int(cfg["weights"].get("confidence_high", 6)), "mid": int(cfg["weights"].get("confidence_mid", 4))}, "policy": {k: v for k, v in (cfg.get("policy") or {}).items() if k != "signer"} or None,   # 서명자 이름은 싣지 않음 "flag_labels": scoring.FLAG_LABELS,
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
    golf = build_golf(cfg, items, st_reviews)
    if golf:
        out["golf"] = golf
    schema = read_json(SCRIPTS / "schema" / "restaurants.schema.json")
    jsonschema.validate(out, schema)

    it = cfg["encryption"]["pbkdf2_iterations"]
    write_json(DATA / "restaurants.enc.json", encrypt_json(out, code, it), compact=True)
    write_json(DATA / "changes.enc.json", encrypt_json(changes, code, it), compact=True)
    state.update(prev_snapshot=snap_prev, snapshot=snapshot, month=month, mock=bool(mock),
                 llm_cache={h: cache[h] for h in used_hashes if h in cache})
    if col.get("public_cache"):
        state["public_cache"] = col["public_cache"]          # 공공데이터포털 장애 시 다음 실행이 이 목록으로 계속
    if col.get("discovery_seeded"):
        state["discovery_seeded"] = True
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
