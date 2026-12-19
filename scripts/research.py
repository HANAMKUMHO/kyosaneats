"""AI 조사 — 실제로 가서 먹을 수 있는 가게만 골라 정보를 채운다 (3단계 깔때기).

  0. 무료 거르기   : 한 칸에 상호 여러 개(배달 브랜드 의심)·골프장 그늘집·사내식당·카페 등 제외 (API 호출 없음)
  1. 실존 확인     : Haiku + 웹 검색 1번 — 최근 1년 매장 식사 흔적이 없으면 '흔적 없음'·'배달 전용'으로 끝
  2. 정밀 조사     : Haiku + 웹 검색 2번으로 근거 수집 → Sonnet 이 같은 가게인지·숫자를 검증하고 기준표대로 평가
  (기존 조사 식당의 빈 칸 채우기는 실존이 확인된 곳이라 2단계만)

결과는 data/research.enc.json(현장 코드로 암호화)에 장부로 쌓인다. 한 번 조사한 곳은 refresh_months 동안 다시 하지 않는다.
돈이 헛으로 나가지 않게:
  --estimate  : API 호출 없이 대상 수·예상 비용만 계산 (0원)
  --budget    : 실제 사용량(토큰·검색 횟수)을 호출마다 더해, 넘기기 전에 멈춤
  --limit     : 이번 실행에서 조사할 최대 곳 수
  한 곳 끝날 때마다 장부 저장 → 중간에 끊겨도 이미 낸 돈의 결과는 남음
  처음 호출부터 설정 오류(400·401·403·404)가 나면 돈을 쓰기 전에 중단

실행:  python scripts/research.py --scope fill --limit 10 --budget 1 [--estimate] [--compare 10]
       (먼저 python scripts/collect_apis.py --export-candidates 로 data/raw/candidates.json 을 만든다)
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import logging
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import (RAW, Http, haversine_m, load_config, month_str, now_kst, passcode, read_json, setup_logging,
                    sha1, walk_min_to_home)
from sources import curated as cur
from sources import research_ledger as ledger
from sources.evidence import core_name

log = logging.getLogger("research")
API = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1").rstrip("/")

DEFAULTS = {
    "collect_model": "claude-haiku-5-5",
    "verify_model": "claude-sonnet-5-5",
    "ws_tool": "web_search_20250305",
    "exist_searches": 2,         # 1번째 검색에서 못 찾으면 다른 검색어로 1번 더 (찾으면 1번으로 끝)
    "collect_searches": 2,
    "fetch_tool": "web_fetch_20250910",   # 검색 결과 페이지를 직접 열어 주소·메뉴 확인 (추가 요금 없음, 읽은 분량만 토큰 비용)
    "exist_fetches": 2,
    "collect_fetches": 3,
    "fetch_max_tokens": 6000,             # 페이지 하나에서 읽을 최대 분량
    "refresh_months": 6,
    "site_m": 2000,
    "home_walk_max": 15,
    "concurrency": 4,
    "max_minutes": 320,
    "ghost_zone_m": 1000,                 # 현장에서 이 거리 안(구도심)은 인터넷 흔적 없는 가게가 대부분
    "ghost_zone_cats": ["주점", "기타"],   # 위 구역에서 이 업종은 조사 없이 무료로 버림 (시험 결과 주점 0/8 · 기타 1/10 확인)
    "ghost_zone_skip": False,             # True 면 위 구역 전체를 조사 없이 버림          # 이 시간이 지나면 새 가게 조사를 멈추고 저장 (Actions 6시간 한도 안에서 사이트 반영까지 끝내기 위해)
    "blocked_domains": ["place.naver.com", "m.place.naver.com", "pcmap.place.naver.com", "map.naver.com",
                        "map.kakao.com", "place.map.kakao.com", "kimcaddie.com", "localmap.co.kr", "duli.co.kr"],
    # 달러 / 100만 토큰. Haiku 5.5 는 한 요청 입력이 10만 토큰을 넘으면 비싼 요금
    "prices": {"claude-haiku-5-5": {"in": 0.10, "out": 0.50, "in_long": 0.50, "out_long": 2.50, "long_over": 100000},
               "claude-sonnet-5-5": {"in": 2.0, "out": 10.0}, "search": 0.01},
    # 견적용 평균 (장부에 실제 기록이 10건 넘게 쌓이면 실제 평균으로 바뀜)
    "est": {"exist": 0.018, "deep": 0.040, "fill": 0.040, "survive": 0.6},
}

BAN_SRC = ("place.naver", "map.naver", "map.kakao", "place.map.kakao", "kimcaddie", "localmap", "duli.co.kr", "jidoro",
           "store114", "the114", "findby", "bizno", "moneypin", "realty.daangn")
NOT_EAT_CAT = re.compile(r"카페|커피|제과|베이커리|떡|아이스크림|빙수|편의점|정육|키즈|다방|찻집|라이브카페|출장|케이터링|도시락|반찬|푸드트럭")
CAFE_NAME = re.compile(r"커피|카페|cafe|coffee|베이커리|bakery|빵집|빵먹는|제과|와플|호두과자|파티쉐|티쉐|디저트|마카롱|케이크|도넛|꽈배기|꽈베기"
                       r"|젤라또|요거트|버블티|빙수|떡집|찻집|다방", re.I)
NOT_EAT_NAME = re.compile(r"그늘집|클럽하우스|구내식당|사내식당|직원식당|급식|위탁|케이터링|푸드트럭|도시락|반찬|밀키트|공유주방|배달전문|배달전용|딜리버리")
MALL = re.compile(r"스타필드|롯데몰|아울렛|푸드코트|푸드홀|백화점")
FLAG_CODES = ["PORTION_DOWN", "OWNER_CHANGED", "PRICE_UP", "SLOW_SERVING", "PARKING_STRICT", "RUDE", "QUALITY_DOWN", "CLOSED_RUMOR"]
HHMM = re.compile(r"^\d{1,2}:\d{2}$")
DELIVERY_NAME = re.compile(r"샐러드|포케|토스트|샌드위치|버거|피자|치킨|족발|보쌈|찜닭|마라|떡볶이|도시락|덮밥|밀키트")
SHARED_DINNER = re.compile(r"고기|갈비|삼겹|목살|곱창|막창|대창|족발|보쌈|횟집|활어|수산|회센터|오리|장어|샤브|뷔페|한정식|코스|아구|아귀|대게|킹크랩|오마카세")
HOME_UNIT = re.compile(r"아파트|[0-9]+동\s*[0-9]+호")
SHOP_BLDG = re.compile(r"상가|근린|프라자|플라자|타워|빌딩|센터|스퀘어|몰|시티|애비뉴|스테이트|캐슬|파크")


class ConfigError(Exception):
    """키·모델·도구 설정 오류 — 돈 쓰기 전에 멈춘다."""


class Stop(Exception):
    """한도·서버 혼잡 — 지금까지 결과를 저장하고 멈춘다."""


# ════════════════════════════════════════════════════════════
#  Claude 호출 + 실제 비용 계산
# ════════════════════════════════════════════════════════════
class Claude:
    def __init__(self, key: str, rc: dict):
        self.h = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        self.http = Http(min_interval=0.2, retries=3)
        self.rc = rc
        self.lock = threading.Lock()
        self.usd = 0.0
        self.searches = 0
        self.calls = 0
        self.fetch_ok = bool(rc.get("fetch_tool"))

    def fetch(self, n: int) -> dict:
        t = {"type": self.rc["fetch_tool"], "name": "web_fetch", "max_uses": int(n),
             "max_content_tokens": int(self.rc.get("fetch_max_tokens") or 6000)}
        if self.rc.get("blocked_domains"):
            t["blocked_domains"] = list(self.rc["blocked_domains"])
        return t

    def tools(self, n_search: int, n_fetch: int) -> list[dict]:
        out = [self.ws(n_search)]
        if self.fetch_ok and n_fetch:
            out.append(self.fetch(n_fetch))
        return out

    def ws(self, n: int) -> dict:
        t = {"type": self.rc["ws_tool"], "name": "web_search", "max_uses": int(n),
             "user_location": {"type": "approximate", "city": "Hanam", "region": "Gyeonggi-do", "country": "KR", "timezone": "Asia/Seoul"}}
        if self.rc.get("blocked_domains"):
            t["blocked_domains"] = list(self.rc["blocked_domains"])
        return t

    def cost(self, model: str, u: dict) -> float:
        p = self.rc["prices"].get(model) or {"in": 3.0, "out": 15.0}
        inp, cw, cr, out = (int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
        rin, rout = p["in"], p["out"]
        if p.get("long_over") and inp + cw + cr > p["long_over"]:
            rin, rout = p["in_long"], p["out_long"]
        usd = (inp * rin + cw * rin * 1.25 + cr * rin * 0.1 + out * rout) / 1e6
        n = int(((u.get("server_tool_use") or {}).get("web_search_requests")) or 0)
        return usd + n * self.rc["prices"].get("search", 0.01), n

    def call(self, model: str, system: str, user: str, tools: list, max_tokens: int = 2000) -> tuple[dict, float, int]:
        body = {"model": model, "max_tokens": max_tokens, "system": system, "tools": tools,
                "tool_choice": {"type": "auto"}, "messages": [{"role": "user", "content": user}]}
        content, usd, n = [], 0.0, 0
        for _ in range(4):                        # 긴 검색은 pause_turn 으로 멈출 수 있음 → 이어 받기
            try:
                msg = self.http.post_json(f"{API}/messages", "anthropic", headers=self.h, json=body, timeout=300)
            except RuntimeError as e:
                s = str(e)
                if re.search(r"HTTP (400|401|403|404)", s):
                    raise ConfigError(s[:400])
                raise Stop(f"API 응답 실패: {s[:200]}")
            c, k = self.cost(model, msg.get("usage") or {})
            usd, n = usd + c, n + k
            content += msg.get("content") or []
            if msg.get("stop_reason") != "pause_turn":
                break
            body = dict(body, messages=body["messages"] + [{"role": "assistant", "content": msg.get("content") or []}])
        with self.lock:
            self.usd += usd
            self.searches += n
            self.calls += 1
        for b in content:                          # 검색 도구 오류 (한도·과부하) → 이번 실행 중단
            if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), dict):
                code = b["content"].get("error_code")
                if code == "too_many_requests":
                    raise Stop("웹 검색 속도 제한(too_many_requests)")
        return {"content": content}, usd, n

    @staticmethod
    def tool_input(msg: dict, name: str) -> dict | None:
        texts = []
        for b in msg.get("content") or []:
            if b.get("type") == "tool_use" and b.get("name") == name:
                return b.get("input") or {}
            if b.get("type") == "text":
                texts.append(b.get("text") or "")
        m = re.search(r"\{.*\}", "\n".join(texts), re.S)
        if m:
            try:
                o = json.loads(m.group(0))
                return o if isinstance(o, dict) else None
            except Exception:
                return None
        return None

    @staticmethod
    def result_urls(msg: dict) -> list[dict]:
        out, seen = [], set()
        for b in msg.get("content") or []:
            if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
                for r in b["content"]:
                    u = (r or {}).get("url")
                    if u and u not in seen:
                        seen.add(u)
                        out.append({"url": u, "page_age": str(r.get("page_age") or "")[:20]})
        return out

    def preflight(self, models: list[str]) -> None:
        """검색 없이 짧게 한 번씩 불러 키·모델·검색 도구 설정을 확인 (각 $0.001 미만)."""
        for m in models:
            try:
                self.call(m, "설정 확인용 호출이다. 검색하지 말고 OK 한 단어만 답한다.", "OK", [self.ws(1)], max_tokens=20)
            except ConfigError as e:
                hint = "웹 검색이 조직 설정(Console → Settings → Capabilities)에서 꺼져 있습니다." if "web search" in str(e).lower() else ""
                raise ConfigError(f"{m} 사전 확인 실패 — {hint} {e}")
        if self.fetch_ok:                         # 페이지 열기 도구는 안 되면 끄고 계속 (검색만으로 진행)
            try:
                self.call(self.rc["collect_model"], "설정 확인용 호출이다. 도구를 쓰지 말고 OK 한 단어만 답한다.", "OK",
                          [self.ws(1), self.fetch(1)], max_tokens=20)
            except ConfigError as e:
                self.fetch_ok = False
                log.warning("페이지 열기(web_fetch) 도구를 쓸 수 없어 검색만으로 진행합니다: %s", str(e)[:160])
        log.info("사전 확인 통과: %s (비용 $%.4f)", ", ".join(models), self.usd)


# ════════════════════════════════════════════════════════════
#  도구 정의 (구조화된 답)
# ════════════════════════════════════════════════════════════
T_EXIST = {"name": "record_exist", "description": "실존 확인 결과를 기록한다.", "input_schema": {
    "type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["dinein", "delivery", "closed", "not_restaurant", "none"]},
        "matched_by": {"type": "string", "enum": ["address", "phone", "name_area", "none"]},
        "urls": {"type": "array", "maxItems": 3, "items": {"type": "object", "properties": {
            "url": {"type": "string"}, "date": {"type": ["string", "null"]},
            "kind": {"type": "string", "enum": ["review_page", "blog", "profile", "menu", "delivery_app", "news", "other"]}},
            "required": ["url", "kind"]}},
        "note": {"type": "string"}},
    "required": ["verdict", "matched_by", "urls", "note"]}}

T_EVID = {"name": "record_evidence", "description": "찾은 근거를 출처별로 기록한다.", "input_schema": {
    "type": "object", "properties": {
        "sources": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
            "n": {"type": "integer"}, "url": {"type": "string"}, "date": {"type": ["string", "null"]},
            "kind": {"type": "string", "enum": ["review_page", "blog", "profile", "menu", "delivery_app", "news", "other"]},
            "ad": {"type": "boolean"},
            "address_or_phone_seen": {"type": ["string", "null"]},
            "facts": {"type": "array", "maxItems": 10, "items": {"type": "string"}}},
            "required": ["n", "url", "kind", "facts"]}},
        "note": {"type": "string"}},
    "required": ["sources"]}}

SRC = {"type": "array", "items": {"type": "integer"}}
T_PLACE = {"name": "record_place", "description": "검증·평가 결과를 기록한다.", "input_schema": {
    "type": "object", "properties": {
        "same_store": {"type": "boolean"},
        "verdict": {"type": "string", "enum": ["real", "delivery", "closed", "none"]},
        "summary": {"type": "string"}, "category_sub": {"type": ["string", "null"]},
        "menu": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "price": {"type": "integer"},
            "unit": {"type": "string", "enum": ["1인", "2인", "3인", "4인", "소", "중", "대", "병", "기타"]},
            "serves": {"type": "integer"}, "kind": {"type": "string", "enum": ["main", "side", "rice", "drink", "alcohol"]}, "src": SRC},
            "required": ["name", "price", "unit", "serves", "kind"]}},
        "parking": {"type": "object", "properties": {
            "type": {"type": "string", "enum": ["전용무료", "건물", "전용유료", "공영", "노상", "없음", "미확인"]},
            "peak": {"type": ["integer", "null"]}, "note": {"type": ["string", "null"]}}},
        "hours": {"type": "object", "properties": {
            "lunch_open": {"type": ["string", "null"]}, "break_time": {"type": ["string", "null"]},
            "closed": {"type": ["string", "null"]}, "close": {"type": ["string", "null"]},
            "last_order": {"type": ["string", "null"]}, "dinner": {"type": ["boolean", "null"]}}},
        "eval": {"type": "object", "properties": {
            "revisit": {"type": ["integer", "null"]}, "side_soup": {"type": ["integer", "null"]}, "no_decline": {"type": ["integer", "null"]},
            "serving_speed": {"type": ["integer", "null"]}, "workwear_friendly": {"type": ["integer", "null"]},
            "hygiene_service": {"type": ["integer", "null"]}, "group_seating": {"type": ["boolean", "null"]}, "room": {"type": ["boolean", "null"]}}},
        "solo": {"type": "object", "properties": {
            "order": {"type": ["boolean", "null"]}, "seat": {"type": ["boolean", "null"]}, "drink": {"type": ["boolean", "null"]},
            "menu": {"type": "array", "maxItems": 3, "items": {"type": "string"}}}},
        "pros": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
        "cons": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
        "keywords": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
        "tips": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
        "flags": {"type": "array", "items": {"type": "string", "enum": FLAG_CODES}},
        "confidence": {"type": "string", "enum": ["low", "mid", "high"]},
        "sources_used": SRC, "ad_sources": SRC, "why": {"type": "string"}},
    "required": ["same_store", "verdict", "summary", "sources_used", "confidence", "why"]}}

COMMON_RULES = """규칙
- 같은 가게인지 반드시 확인: 도로명·건물명·지번 또는 전화번호가 입력과 맞아야 한다. 이름만 같은 다른 지점·다른 동네 가게는 쓰지 않는다.
- 숫자(가격·시간)는 페이지에 실제로 적힌 것만 쓴다. 추정·평균 금지. 모르면 null.
- 후기 문장을 그대로 옮기지 않는다. 사실만 짧게 자기 말로 쓴다. 작성자 이름·인용부호·이모지 금지.
- 체험단·협찬·광고 글은 ad=true 로 표시한다."""

SYS_EXIST = f"""너는 경기도 하남시 식당 목록에서 '지금 손님이 가서 앉아 먹을 수 있는 가게인지'만 확인하는 담당이다.
순서
1) web_search: '가게이름 하남 동이름' (동 이름은 주소에서). 검색 결과 요약에는 주소가 잘 안 나오므로 요약만 보고 포기하지 않는다.
2) 결과에 식당 정보 페이지(diningcode, siksinhot, tabling, catchtable, polle, mangoplate, daangn 가게 프로필, 블로그 후기)가 있으면
   web_fetch 로 열어 주소·전화·메뉴·영업시간을 확인한다 (최대 2개).
3) 그래도 같은 가게를 못 찾았을 때만 web_search 를 한 번 더: '가게이름 도로명' 또는 전화번호.
판정
- dinein: 같은 가게이고 매장 식사 흔적(방문 후기·메뉴판·영업시간·좌석 언급)이 있다. 날짜가 안 보이는 가게 프로필도 폐업 표시가 없으면 인정.
  같은 가게 = 도로명+번지가 맞음(address) / 전화가 맞음(phone) / 이름과 하남 같은 동네가 맞고 다른 지점일 가능성이 낮음(name_area).
- delivery: 배달앱·배달 전용 흔적만 있고 매장 식사 흔적이 없다.
- closed: 폐업·이전·장기 휴업 언급이 최근 자료에 있다.
- not_restaurant: 식사·술을 파는 가게가 아니거나(카페 전용·공장·회사 등) 골프장·사내식당처럼 일반인이 못 쓰는 곳이다.
- none: 위 방법을 다 써도 같은 가게로 볼 만한 결과가 없다.
{COMMON_RULES}
urls 에는 같은 가게라고 본 페이지를 넣는다. note 는 판단 근거 한 문장(40자 이내).
마지막에 반드시 record_exist 도구를 한 번 호출해 답한다. 글로만 답하지 않는다."""

FIELDS = {
    "hours": "영업시간(점심 오픈, 브레이크타임, 정기휴무, 평일 마감, 라스트오더, 저녁 영업 여부)",
    "menu": "대표 메뉴와 가격(1인분 기준인지, 2인 이상 메뉴인지)",
    "parking": "주차(가게 전용·건물·공영·노상·없음, 점심 혼잡, 큰 차 가능)",
    "solo": "혼자 저녁 먹기(1인 메뉴·1인 세트, '2인 이상 주문' 제한, 바 좌석·1인석, 혼술)",
    "seats": "좌석(단체석·룸), 서빙 속도, 작업복 차림 분위기, 청결·친절",
    "trend": "최근 3개월 맛·양 변화, 가격 인상, 사장 변경, 폐업·이전 소문",
}


def sys_collect(fields: list[str], n: int) -> str:
    want = "\n".join(f"- {FIELDS[f]}" for f in fields)
    return f"""너는 경기도 하남시 식당 정보 수집 담당이다. web_search 를 최대 {n}번 쓰고, 찾은 식당 정보 페이지는 web_fetch 로 직접 열어(최대 3개)
아래 항목의 근거를 모은다. 검색 요약만으로는 메뉴·가격·시간이 빠지기 쉬우니 페이지를 열어 확인한다. 판단이나 점수는 매기지 않는다.
모을 것
{want}
이미 찾은 페이지가 주어지면 그 가게가 맞는지 확인하면서 빈 항목을 찾는다.
쓸 만한 출처: diningcode, siksinhot, tabling, catchtable, polle, daangn 가게 프로필, mangoplate, 블로그 후기(날짜 확인), 매장 공식 인스타.
네이버 플레이스·카카오맵 페이지는 쓰지 않는다.
{COMMON_RULES}
마지막에 반드시 record_evidence 도구로 답한다(찾은 것이 적어도 확인한 출처는 적는다). 출처마다 n(1부터), url, 날짜(YYYY-MM, 모르면 null), kind(review_page=후기가 여러 건 모인 페이지, blog=후기 글 1건, profile=가게 정보, menu=메뉴판), 광고 여부, 그 페이지에 보이는 주소·전화, facts(사실 한 줄씩, 60자 이내, 최대 10개)를 적는다."""


def sys_verify(rubric: str, fill: list[str] | None) -> str:
    task = ("이번에는 아래 항목만 채운다: " + ", ".join(FIELDS[f] for f in fill) + ". 나머지 항목은 비워 둔다.") if fill else \
        "가게 전체를 평가한다."
    return f"""너는 건설 현장 직원용 식당 가이드의 검증·평가 담당이다. 수집 담당이 모은 근거 묶음만 보고 record_place 도구로 답한다. 검색은 하지 않는다.
1단계 검증
- same_store: 근거의 주소·전화가 입력 가게와 맞는 출처가 하나라도 있으면 true. 주소·전화가 안 보여도 가게 이름과 하남의 같은 동네가 맞고
  다른 지점이라는 근거가 없으면 true. 다른 지점·다른 동네 근거는 버린다.
- verdict: real(매장 식사 가능) / delivery(배달 전용) / closed(폐업·이전) / none(같은 가게 근거 없음).
- 근거끼리 숫자가 다르면 날짜가 최근인 쪽을 쓰고, 애매하면 null.
- sources_used 에 실제로 쓴 출처 번호, ad_sources 에 광고 출처 번호.
2단계 평가: {task}
{rubric}
- solo.order: 혼자 가서 1인분을 시킬 수 있으면 true, '2인 이상 주문'·나눠 먹는 메뉴뿐이면 false, 근거 없으면 null.
- hours 시간은 "HH:MM", break_time 은 "HH:MM~HH:MM", closed 는 '일요일' 처럼.
- summary 40자 이내, pros·cons·keywords 15자 이내, tips 30자 이내.
- why: 판정 근거 한 문장(50자 이내)."""


def load_rubric() -> str:
    from common import SCRIPTS
    p = SCRIPTS / "prompts" / "screen_v1.md"
    t = p.read_text(encoding="utf-8") if p.exists() else ""
    m = re.search(r"## 항목별 기준\n(.*)", t, re.S)
    rub = (m.group(1) if m else "").strip()
    return "평가 기준 (근거 번호는 출처 n 을 쓴다)\n" + re.sub(r"src_ids", "sources_used", rub)


# ════════════════════════════════════════════════════════════
#  대상 고르기
# ════════════════════════════════════════════════════════════
def dom(u: str) -> str:
    d = re.sub(r"^https?://", "", str(u or "")).split("/")[0].lower()
    for p in ("www.", "m."):
        d = d.removeprefix(p)
    return d


def months_since(day: str | None, today: dt.date) -> int:
    m = re.match(r"(\d{4})-(\d{2})", str(day or ""))
    return 999 if not m else (today.year * 12 + today.month) - (int(m[1]) * 12 + int(m[2]))


def full_addr(a: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"\((?:[^)]*동)\)\s*$", "", str(a or "")))


def ghost_score(row: dict, phone_count: dict) -> tuple[int, list[str]]:
    """유령·배달 전용 의심 점수 (공공데이터만으로, 무료). 3점 이상이면 조사하지 않고 뺀다."""
    a, n, ph = row.get("address") or "", row.get("name") or "", row.get("phone")
    pts, why = 0, []
    if ph and phone_count.get(ph, 0) >= 2:
        pts += 3; why.append("같은 전화로 상호 여러 개")
    if HOME_UNIT.search(a) and not SHOP_BLDG.search(a):
        pts += 3; why.append("아파트 세대 주소")
    if "일부" in a and not ph:
        pts += 1; why.append("가게 안 가게 주소·전화 없음")
        if DELIVERY_NAME.search(n):
            pts += 2; why.append("배달형 업종")
    if re.search(r"주식회사|\(주\)|유한회사", n) and not ph:
        pts += 1; why.append("법인명 상호")
    return pts, why


def soft_skip(row: dict, why: str, today: dt.date) -> str | None:
    """이번엔 조사하지 않고 미뤄 둘 곳 (장부에 안 남김 → 나중에 다시 대상이 됨)."""
    p = str(row.get("permit") or "")
    if re.match(r"\d{4}-\d{2}-\d{2}", p) and (today - dt.date.fromisoformat(p)).days < 60:
        return "개업 2달 이내(후기 쌓인 뒤 조사)"
    if why == "숙소 도보" and SHARED_DINNER.search((row.get("category") or "") + " " + (row.get("name") or "")):
        return "숙소권 고기·회 등 1인 저녁 어려운 업종"
    return None


CORP = re.compile(r"주식회사|\(주\)|㈜|유한회사|농업회사법인")
NOT_FOOD_BIZ = re.compile(r"세라믹|산업|건설|건축|엔지니어링|물산|상사|테크|전자|기계|철강|인테리어|부동산|중개|물류|운수|개발")


def prefilter(row: dict, unit_count: dict, unit_cats: dict, phone_count: dict | None = None) -> str | None:
    cat, name, addr = row.get("category") or "", row.get("name") or "", row.get("address") or ""
    if CORP.search(name) and NOT_FOOD_BIZ.search(CORP.sub("", name)):
        return "식당이 아닌 회사 이름(구내식당 등)"
    if NOT_EAT_CAT.search(cat):
        return "카페·제과 등 식사 외 업종"
    if NOT_EAT_NAME.search(name):
        return "그늘집·사내식당·배달 전용 등"
    if CAFE_NAME.search(name):
        return "카페·제과 등 식사 외 업종"
    k = full_addr(addr)
    if unit_count.get(k, 0) >= 3 and not MALL.search(addr) and ("일부" in addr or len(unit_cats.get(k, set())) == 1):
        return "한 칸에 상호 여러 개(배달 브랜드 의심)"
    if phone_count is not None:
        pts, why = ghost_score(row, phone_count)
        if pts >= 3:
            return "유령·배달 전용 의심(" + "·".join(why[:2]) + ")"
    return None


def _pick_names() -> set:
    try:
        import taste_signals
        return set(taste_signals.picks())
    except Exception:
        return set()


PICK_NAMES = _pick_names()


def build_targets(scope: str, rows: list[dict], curated: list[dict], led: dict, cfg: dict, rc: dict) -> tuple[list[dict], collections.Counter]:
    today = now_kst().date()
    items = led.get("items", {})
    # '못 찾음(none)'은 검색 2번 방식(rv 2)으로 확인한 것만 믿음 — 예전 1번 검색 결과는 다시 조사
    fresh = lambda key: key in items and items[key].get("verdict") not in (None, "error") \
        and not (items[key].get("verdict") == "none" and int(items[key].get("rv") or 1) < 3) \
        and not ledger.recheck(items[key]) \
        and months_since(items[key].get("checked"), today) < int(rc["refresh_months"])
    cur_names = {core_name(c["name"]) for c in curated}
    def is_curated(r):
        if r.get("kind") == "curated" or core_name(r["name"]) in cur_names or core_name(r.get("reg_name") or "") in cur_names:
            return True
        return any(cur.name_sim(c["name"], r["name"]) >= 0.8 and c.get("geo")
                   and haversine_m(c["geo"]["lat"], c["geo"]["lng"], r["lat"], r["lng"]) <= 300 for c in curated)
    unit_count = collections.Counter(full_addr(r["address"]) for r in rows)
    phone_count = collections.Counter(re.sub(r"\D", "", r["phone"]) for r in rows if r.get("phone"))
    phone_count = {k: v for k, v in phone_count.items() if len(k) >= 8}
    unit_cats: dict[str, set] = collections.defaultdict(set)
    for r in rows:
        unit_cats[full_addr(r["address"])].add((r.get("category") or "").split(">")[0].strip())
    near_m = int((cfg.get("selection") or {}).get("license_all_within_m") or 2500)
    near_max = int((cfg.get("selection") or {}).get("license_all_max") or 220)
    hw = lambda r: walk_min_to_home(r["lat"], r["lng"], cfg) if r.get("lat") else None
    stats = collections.Counter()
    out, seen = [], set()

    def add_new(r, why, force_drop=None):
        key = "p:" + str(r["src_id"])
        if key in seen:
            return
        seen.add(key)
        if fresh(key):
            stats["이미 조사함"] += 1
            return
        if is_curated(r):
            stats["직접 조사 목록에 있음"] += 1
            return
        sk = soft_skip(r, why, today)
        if sk:
            stats["미룸: " + sk] += 1
            return
        reason = force_drop or prefilter({**r, "phone": re.sub(r"\D", "", r["phone"]) if r.get("phone") else None}, unit_count, unit_cats, phone_count)
        out.append({"key": key, "kind": "new", "row": r, "why": why, "drop": reason})

    want = {"fill": ["fill"], "site2km": ["site"], "home15": ["home"], "all": ["fill", "site", "home"]}[scope]
    if "fill" in want:
        anchor = cfg.get("anchor") or {}
        a = (float(anchor["lat"]), float(anchor["lng"])) if anchor.get("lat") and anchor.get("lng") else None
        for c in curated:
            if not c.get("geo"):
                continue
            key = "f:" + c["id"]
            if key in seen:
                continue
            h, s, pk = c.get("hours") or {}, c.get("solo") or {}, c.get("parking") or {}
            need = []
            if not c.get("sources") and not c.get("menu"):        # 이름·위치만 있는 집(임직원 추천으로 넣은 곳 등) → 전체 조사
                need += list(FIELDS)
            w = walk_min_to_home(c["geo"]["lat"], c["geo"]["lng"], cfg)
            if w is not None and w <= int(rc["home_walk_max"]) and h.get("dinner") is not False \
                    and (not h.get("close") or s.get("order") is None):
                need += ["hours", "solo"]
            if a and haversine_m(a[0], a[1], c["geo"]["lat"], c["geo"]["lng"]) <= 1500 and pk.get("type") in (None, "", "미확인"):
                need += ["parking"]
            if not need:
                continue
            seen.add(key)
            if fresh(key):
                stats["이미 조사함"] += 1
                continue
            pick = core_name(c["name"]) in PICK_NAMES
            out.append({"key": key, "kind": "fill", "cur": c, "need": sorted(set(need)), "why": "임직원 추천" if pick else "빈 칸 채우기", "pick": pick})
        out.sort(key=lambda x: not x.get("pick"))                  # 임직원 추천 집부터
        near = sorted([r for r in rows if r.get("dist_m") is not None and r["dist_m"] <= near_m], key=lambda r: r["dist_m"])
        near = [r for r in near if not is_curated(r)][:near_max]
        for r in near:
            add_new(r, "현장 인근 미개척")
    if "site" in want:
        # 먼 곳부터 조사: 현장 바로 옆 구도심은 흔적 없는 가게가 대부분이라, 확인될 가능성이 높은 곳(스타필드·창우동 쪽)을 먼저 끝냄
        gz = int(rc.get("ghost_zone_m") or 0)
        gcats = tuple(rc.get("ghost_zone_cats") or ())
        for r in sorted([r for r in rows if (r.get("dist_m") or 1e9) <= int(rc["site_m"])], key=lambda r: -r["dist_m"]):
            if gz and r["dist_m"] < gz:
                main = (r.get("category") or "").split(">")[0].strip()
                if rc.get("ghost_zone_skip"):                     # 장부에 '무료 거르기'로 남겨 목록에서도 뺌 (0원)
                    add_new(r, "현장 2km", f"현장 {gz}m 안 구도심(설정으로 제외)")
                    continue
                if main in gcats:
                    add_new(r, "현장 2km", f"현장 {gz}m 안 {'·'.join(gcats)}(흔적 없는 가게가 대부분)")
                    continue
            add_new(r, "현장 2km")
    if "home" in want:
        hrows = [(hw(r), r) for r in rows]
        for w, r in sorted([x for x in hrows if x[0] is not None and x[0] <= int(rc["home_walk_max"])], key=lambda x: x[0]):
            add_new(r, "숙소 도보")
    for t in out:
        stats["새 가게" if t["kind"] == "new" else "빈 칸 채우기"] += 1
        if t.get("drop"):
            stats["무료 거르기: " + t["drop"]] += 1
    return out, stats


def averages(led: dict, rc: dict) -> dict:
    est = dict(rc["est"])
    by = collections.defaultdict(list)
    for e in led.get("items", {}).values():
        for k, v in (e.get("usd_parts") or {}).items():
            by[k].append(v)
    for k in ("exist", "deep", "fill"):
        if len(by[k]) >= 10:
            est[k] = sum(by[k]) / len(by[k])
    deep_n = len(by["deep"])
    exist_n = len(by["exist"])
    if exist_n >= 10:
        est["survive"] = max(0.1, min(1.0, deep_n / exist_n))
    return est


def estimate(targets: list[dict], est: dict) -> tuple[float, int, int]:
    n_new = sum(1 for t in targets if t["kind"] == "new" and not t.get("drop"))
    n_fill = sum(1 for t in targets if t["kind"] == "fill")
    usd = n_new * (est["exist"] + est["survive"] * est["deep"]) + n_fill * est["fill"]
    return usd, n_new, n_fill


# ════════════════════════════════════════════════════════════
#  조사 실행
# ════════════════════════════════════════════════════════════
def place_text(name, address, category, phone, extra="") -> str:
    return f"가게: {name}\n주소: {address}\n업종: {category}\n전화: {phone or '모름'}\n{extra}".strip()


def build_sources(ev: list[dict], used: set, ads: set) -> list[dict]:
    out, have = [], {}
    for s in ev:
        if s.get("n") not in used:
            continue
        d = dom(s.get("url"))
        if not d or any(b in d for b in BAN_SRC):
            continue
        date = str(s.get("date") or "")[:7] or str(now_kst().year)
        w = 2 if s.get("kind") == "review_page" else 1
        if d in have:
            have[d]["weight"] = max(have[d]["weight"], w)
            continue
        have[d] = {"domain": d, "date": date[:4], "weight": w, "ad": s.get("n") in ads}
        out.append(have[d])
    return out


def clean_hours(h: dict) -> dict:
    out = {}
    for k in ("lunch_open", "close", "last_order"):
        v = (h or {}).get(k)
        if v and HHMM.match(str(v)):
            out[k] = str(v)
    bt = (h or {}).get("break_time")
    if bt and re.match(r"^\d{1,2}:\d{2}\s*[~\-]\s*\d{1,2}:\d{2}$", str(bt)):
        out["break_time"] = re.sub(r"\s*[-~]\s*", "~", str(bt))
    if (h or {}).get("closed"):
        out["closed"] = str(h["closed"])[:20]
    if isinstance((h or {}).get("dinner"), bool):
        out["dinner"] = h["dinner"]
    return out


def to_place(row: dict, v: dict, ev: list[dict]) -> dict:
    main, _, sub = (row.get("category") or "기타").partition(">")
    used, ads = set(v.get("sources_used") or []), set(v.get("ad_sources") or [])
    ev_ = {k: x for k, x in (v.get("eval") or {}).items() if x is not None}
    def num(x):
        try:
            return int(float(str(x).replace(",", "")))
        except Exception:
            return 0
    menu = [{"name": str(m.get("name") or "")[:24], "price": num(m.get("price")), "unit": m.get("unit") or "1인",
             "serves": max(1, num(m.get("serves")) or 1), "kind": m.get("kind") or "main"}
            for m in v.get("menu") or [] if isinstance(m, dict) and m.get("name") and num(m.get("price")) >= 1000][:12]
    pk = v.get("parking") or {}
    solo = {k: x for k, x in (v.get("solo") or {}).items() if x not in (None, [], "")}
    return {
        "id": "c:" + sha1("ai|" + str(row["src_id"]))[:10], "name": row["name"], "address": row["address"],
        "category": {"main": main.strip() or "기타", "sub": (v.get("category_sub") or sub.strip() or main.strip())[:20]},
        "geo": {"lat": float(row["lat"]), "lng": float(row["lng"]), "src": "permit"},
        "checked": month_str(), "summary": str(v.get("summary") or "")[:40],
        "sources": build_sources(ev, used, ads), "menu": menu,
        "parking": {"type": pk.get("type") or "미확인", "peak": pk.get("peak") if isinstance(pk.get("peak"), int) else None,
                    **({"note": str(pk["note"])[:30]} if pk.get("note") else {})},
        "hours": clean_hours(v.get("hours") or {}), "eval": ev_,
        "pros": [str(x)[:15] for x in v.get("pros") or []][:3], "cons": [str(x)[:15] for x in v.get("cons") or []][:3],
        "keywords": [str(x)[:15] for x in v.get("keywords") or []][:4], "tips": [str(x)[:30] for x in v.get("tips") or []][:3],
        "flags": [f for f in v.get("flags") or [] if f in FLAG_CODES], "confidence": v.get("confidence") or "low",
        **({"solo": solo} if solo else {}), "src_id": row["src_id"], "via": "ai",
    }


def to_patch(need: list[str], v: dict, ev: list[dict]) -> dict:
    used, ads = set(v.get("sources_used") or []), set(v.get("ad_sources") or [])
    p: dict = {"sources": build_sources(ev, used, ads)}
    if "hours" in need:
        p["hours"] = clean_hours(v.get("hours") or {})
    if "solo" in need:
        p["solo"] = {k: x for k, x in (v.get("solo") or {}).items() if x not in (None, [], "")}
    if "parking" in need and (v.get("parking") or {}).get("type") not in (None, "", "미확인"):
        pk = v["parking"]
        p["parking"] = {"type": pk["type"], "peak": pk.get("peak") if isinstance(pk.get("peak"), int) else None,
                        **({"note": str(pk["note"])[:30]} if pk.get("note") else {})}
    p["tips"] = [str(x)[:30] for x in v.get("tips") or []][:1]
    if "menu" in need:                                           # 전체 조사(이름·위치만 있던 집)
        full = to_place({"src_id": "-", "name": "", "address": "", "lat": 0, "lng": 0, "category": ""}, v, ev)
        p.update(menu=full["menu"], eval=full["eval"], summary=full["summary"], pros=full["pros"], cons=full["cons"],
                 keywords=full["keywords"], flags=full["flags"], confidence=full["confidence"])
        p["tips"] = full["tips"]
    return p


class Runner:
    def __init__(self, api: Claude, rc: dict, rubric: str):
        self.api, self.rc, self.rubric = api, rc, rubric

    def exist(self, r: dict) -> tuple[dict, float]:
        usd, n, o = 0.0, 0, {}
        for attempt in range(2):                  # 도구로 답하지 않고 끝나면 한 번 더 (그래도 안 되면 error → 다음 실행 때 다시)
            msg, u, k = self.api.call(self.rc["collect_model"], SYS_EXIST,
                                      place_text(r["name"], r["address"], r.get("category"), r.get("phone")),
                                      self.api.tools(self.rc["exist_searches"], self.rc.get("exist_fetches", 0)) + [T_EXIST], max_tokens=2500)
            usd, n = usd + u, n + k
            o = self.api.tool_input(msg, "record_exist") or {}
            if o.get("verdict") in ("dinein", "delivery", "closed", "not_restaurant", "none"):
                break
        else:
            o = {"verdict": "error", "urls": [], "note": "답 형식 오류 — 다음 실행 때 다시"}
        if n == 0 and o["verdict"] != "dinein":
            o = {**o, "verdict": "error", "note": "검색 없이 답함 — 다음 실행 때 다시"}   # 검색 안 하고 낸 부정 판정은 믿지 않음
        return o, usd

    def collect(self, name, address, category, phone, fields, hint_urls, hint_note=None) -> tuple[list[dict], float]:
        hint_note = hint_note or {}
        extra = ("이미 찾은 페이지:\n" + "\n".join(f"- {u.get('url')}" for u in hint_urls[:3])) if hint_urls else ""
        msg, usd, _ = self.api.call(self.rc["collect_model"], sys_collect(fields, self.rc["collect_searches"]),
                                    place_text(name, address, category, phone, extra),
                                    self.api.tools(self.rc["collect_searches"], self.rc.get("collect_fetches", 0)) + [T_EVID], max_tokens=4000)
        o = self.api.tool_input(msg, "record_evidence") or {}
        ev = [s for s in o.get("sources") or [] if isinstance(s, dict) and s.get("url")]
        if hint_urls:                             # 1단계에서 같은 가게로 본 페이지·근거를 항상 함께 넘김 (2단계가 엉뚱한 자료를 모아도 놓치지 않게)
            have = {s.get("url") for s in ev}
            seen = {"address": "주소 일치", "phone": "전화 일치", "name_area": "이름·동네 일치"}.get(hint_note.get("matched_by"))
            ev = ev + [{"url": u.get("url"), "date": u.get("date"), "kind": u.get("kind") or "other", "ad": False,
                        "address_or_phone_seen": seen, "facts": ["1단계 확인 담당이 같은 가게로 판단: " + str(hint_note.get("note") or "")]}
                       for u in hint_urls[:3] if u.get("url") and u.get("url") not in have]
        for i, s in enumerate(ev, 1):
            s["n"] = i
            s["facts"] = [str(f)[:80] for f in (s.get("facts") or [])][:10]
        return ev, usd

    def verify(self, name, address, category, phone, ev, fill=None, model=None, search=0) -> tuple[dict | None, float]:
        packet = place_text(name, address, category, phone) + "\n\n근거 묶음 (원문 아님, 수집 담당 요약):\n" + json.dumps(
            [{k: s.get(k) for k in ("n", "url", "date", "kind", "ad", "address_or_phone_seen", "facts")} for s in ev],
            ensure_ascii=False)
        sysmsg = sys_verify(self.rubric, fill)
        tools = [T_PLACE]
        if search:   # 비교 시험: Sonnet 혼자 검색·판정
            sysmsg = sysmsg.replace("수집 담당이 모은 근거 묶음만 보고", f"web_search 를 최대 {search}번 써서 근거를 직접 찾고").replace(
                "검색은 하지 않는다.", "출처 번호는 검색 결과 순서(1부터)로 매긴다.")
            tools = [self.api.ws(search), T_PLACE]
            packet = place_text(name, address, category, phone)
        msg, usd, _ = self.api.call(model or self.rc["verify_model"], sysmsg, packet, tools, max_tokens=3000)
        v = self.api.tool_input(msg, "record_place")
        if search and v is not None:
            urls = Claude.result_urls(msg)
            v["_ev"] = [{"n": i, "url": u["url"], "date": None, "kind": "other"} for i, u in enumerate(urls, 1)]
        return v, usd

    # ── 한 곳 처리 ──
    def new_place(self, t: dict) -> dict:
        r = t["row"]
        e = {"key": t["key"], "kind": "new", "src_id": r["src_id"], "name": r["name"], "address": r["address"],
             "checked": now_kst().date().isoformat(), "usd_parts": {}, "why": t["why"], "rv": 3}
        if t.get("drop"):
            e.update(verdict="filtered", note=t["drop"])
            return e
        ex, u1 = self.exist(r)
        e["usd_parts"]["exist"] = round(u1, 5)
        e["exist"] = {"verdict": ex["verdict"], "matched_by": ex.get("matched_by"), "note": str(ex.get("note") or "")[:60],
                      "domains": sorted({dom(u.get("url")) for u in ex.get("urls") or [] if u.get("url")})[:3]}
        if ex["verdict"] != "dinein":
            e["verdict"] = ex["verdict"]
            e["note"] = e["exist"]["note"]
            return e
        ev, u2 = self.collect(r["name"], r["address"], r.get("category"), r.get("phone"), list(FIELDS), ex.get("urls") or [], ex)
        e["n_ev"] = len(ev)
        v, u3 = self.verify(r["name"], r["address"], r.get("category"), r.get("phone"), ev)
        e["usd_parts"]["deep"] = round(u2 + u3, 5)
        if not v:
            e.update(verdict="error", note="검증 답 형식 오류")
            return e
        if not v.get("same_store"):
            if ex.get("matched_by") in ("address", "phone"):     # 1단계에서 주소·전화로 확인한 가게는 버리지 않음
                e.update(verdict="thin", note="가게 확인, 정보 부족: " + str(v.get("why") or "")[:45])
            else:
                e.update(verdict="none", note=str(v.get("why") or "같은 가게 근거 없음")[:60])
            return e
        if v.get("verdict") != "real":
            e.update(verdict=v.get("verdict") or "none", note=str(v.get("why") or "")[:60])
            return e
        e.update(verdict="real", note=str(v.get("why") or "")[:60], place=to_place(r, v, ev))
        return e

    def fill(self, t: dict) -> dict:
        c = t["cur"]
        e = {"key": t["key"], "kind": "fill", "target": c["id"], "name": c["name"], "need": t["need"],
             "checked": now_kst().date().isoformat(), "usd_parts": {}, "why": t["why"], "rv": 3}
        cat = f"{(c.get('category') or {}).get('main', '')} > {(c.get('category') or {}).get('sub', '')}"
        ev, u2 = self.collect(c["name"], c["address"], cat, c.get("phone"), t["need"], [])
        v, u3 = self.verify(c["name"], c["address"], cat, c.get("phone"), ev, fill=t["need"])
        e["usd_parts"]["fill"] = round(u2 + u3, 5)
        if not v or not v.get("same_store"):
            e.update(verdict="none", note=str((v or {}).get("why") or "같은 가게 근거 없음")[:60])
            return e
        e.update(verdict="filled", patch=to_patch(t["need"], v, ev), note=str(v.get("why") or "")[:60])
        return e

    def compare(self, t: dict) -> dict:
        """비교 시험: 같은 가게를 Sonnet 혼자(검색 3번 + 판정) 조사. 장부에는 넣지 않고 보고서에만."""
        r = t["row"]
        v, usd = self.verify(r["name"], r["address"], r.get("category"), r.get("phone"), [], model=self.rc["verify_model"],
                             search=self.rc["exist_searches"] + self.rc["collect_searches"])
        return {"usd": usd, "v": v}


def fmt_brief(p: dict | None) -> str:
    if not p:
        return "-"
    h, s, pk = p.get("hours") or {}, p.get("solo") or {}, p.get("parking") or {}
    bits = [f"마감 {h.get('close') or '?'}", f"1인 {'O' if s.get('order') else 'X' if s.get('order') is False else '?'}",
            f"주차 {pk.get('type') or '?'}", f"메뉴 {len(p.get('menu') or [])}", f"출처 {len(p.get('sources') or [])}"]
    return " · ".join(bits)


# ════════════════════════════════════════════════════════════
#  돈 안 새게: 시험 운행 합격 관문 · 실행 중 자동 차단
# ════════════════════════════════════════════════════════════
FOUND = {"real", "thin", "delivery", "closed", "not_restaurant"}   # 인터넷에서 '같은 가게'로 확인된 판정 (none·error 는 못 찾음)
PILOT_FILL_MAX = 3            # 시험 운행에 섞는 빈 칸 채우기 최대 수
PILOT_MIN_NEW = 10            # 새 가게 판정에 필요한 최소 표본
PILOT_MIN_FOUND = 0.12        # 새 가게 중 확인 비율이 이보다 낮으면 불합격 ('흔적 없음'은 한 곳 약 $0.02로 걸러지는 정상 결과라 기준은 고장 감지용)
PILOT_MAX_ERR = 0.2           # 오류 비율이 이보다 높으면 불합격
PILOT_VALID_DAYS = 30         # 합격 유효 기간
BREAK_AFTER = 30              # 본 실행: 새 가게 30곳 조사 후부터 감시
BREAK_FOUND = 0.08            # 본 실행: 확인 비율이 이 아래로 떨어지면 멈춤 (검색 고장 의심)
BREAK_ERR = 0.3               # 본 실행: 오류 비율이 이 위로 올라가면 멈춤 (10곳 이후)


def spread(items: list, n: int) -> list:
    """목록 전체에서 고르게 n개 (앞에서부터 n개가 아니라)."""
    if n <= 0 or not items:
        return []
    if n >= len(items):
        return list(items)
    step = len(items) / n
    return [items[int(i * step + step / 2)] for i in range(n)]


def judge_pilot(run_items: list[dict]) -> dict:
    new = [e for e in run_items if e.get("kind") == "new" and e.get("verdict") != "filtered"]
    fills = [e for e in run_items if e.get("kind") == "fill"]
    n, found = len(new), sum(1 for e in new if e.get("verdict") in FOUND)
    err = sum(1 for e in run_items if e.get("verdict") == "error")
    fill_ok = sum(1 for e in fills if e.get("verdict") == "filled")
    pv = {"new_n": n, "new_found": found, "new_real": sum(1 for e in new if e.get("verdict") == "real"),
          "found_rate": (found / n) if n else 0.0, "err": err, "fill_n": len(fills), "fill_ok": fill_ok, "reasons": []}
    total = len(run_items) or 1
    if err / total > PILOT_MAX_ERR:
        pv["reasons"].append(f"오류가 {err}곳({err / total:.0%}) — API 키·모델·사용 한도를 확인하세요")
    if n >= PILOT_MIN_NEW:
        if pv["found_rate"] < PILOT_MIN_FOUND:
            pv["reasons"].append(f"새 가게를 인터넷에서 확인한 비율이 {pv['found_rate']:.0%}로 기준({PILOT_MIN_FOUND:.0%}) 미만 — "
                                 "검색이 제대로 안 되는 것으로 보입니다")
    elif n:
        pv["reasons"].append(f"새 가게 표본이 {n}곳뿐이라 판단 불가 — 시험 곳 수를 늘리세요(최소 {PILOT_MIN_NEW}곳)")
    elif fills and fill_ok == 0:
        pv["reasons"].append("빈 칸 채우기를 하나도 성공하지 못함")
    elif not fills:
        pv["reasons"].append("조사한 곳이 없음")
    pv["pass"] = not pv["reasons"]
    if pv["pass"]:
        pv["reasons"].append("기준 통과: 확인 비율·오류 비율 정상")
    return pv


def pilot_gate(led: dict, scope: str, force: bool) -> str | None:
    """본 실행 전 확인. 문제가 있으면 막는 이유(문자열), 통과면 None."""
    if force:
        log.warning("시험 운행 확인을 건너뜁니다(--force).")
        return None
    pv = (led.get("pilot") or {}).get(scope) or (led.get("pilot") or {}).get("all")
    if not pv:
        return f"범위 `{scope}` 시험 운행 기록이 없습니다. 먼저 mode: research_pilot (같은 범위)을 실행하세요."
    try:
        age = (now_kst() - dt.datetime.fromisoformat(pv["at"])).days
    except Exception:
        age = 999
    if age > PILOT_VALID_DAYS:
        return f"시험 운행이 {age}일 전이라 만료됐습니다({PILOT_VALID_DAYS}일). 시험 운행을 다시 하세요."
    if not pv.get("pass"):
        return "최근 시험 운행이 불합격입니다: " + " / ".join(pv.get("reasons") or [])
    return None


def pilot_status(led: dict, scope: str) -> list[str]:
    pv = (led.get("pilot") or {}).get(scope) or (led.get("pilot") or {}).get("all")
    if not pv:
        return ["", f"- 시험 운행 기록(범위 `{scope}`): 없음 → 본 실행 전에 research_pilot 필요"]
    return ["", f"- 최근 시험 운행(범위 `{scope}`): {pv.get('at', '')[:16]} · {'합격' if pv.get('pass') else '불합격'} · "
                f"확인 비율 {pv.get('found_rate', 0):.0%} · 남은 예상 ${pv.get('est_rest', 0):.1f}~${pv.get('est_hi', 0):.1f}"]


def breaker(state: dict) -> str | None:
    """본 실행 중 자동 차단: 돈이 헛으로 나가는 흐름이면 멈춤 (그때까지 결과는 저장됨)."""
    if state["new_n"] >= BREAK_AFTER and state["new_found"] / state["new_n"] < BREAK_FOUND:
        return (f"자동 중단: 새 가게 {state['new_n']}곳 중 {state['new_found']}곳만 확인({state['new_found'] / state['new_n']:.0%}) — "
                "검색으로 가게를 거의 못 찾아 돈 낭비 방지로 멈춤")
    if state["done"] >= 10 and state["err"] / state["done"] > BREAK_ERR:
        return f"자동 중단: 오류 {state['err']}곳 / {state['done']}곳 — API 상태를 확인하세요"
    return None


def main() -> None:
    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=["fill", "site2km", "home15", "all"], default="fill")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--budget", type=float, default=1.0, help="이번 실행 최대 사용 금액(달러)")
    ap.add_argument("--estimate", action="store_true", help="API 호출 없이 대상 수·예상 비용만")
    ap.add_argument("--compare", type=int, default=0, help="처음 N곳은 Sonnet 혼자 조사도 함께 해 보고서로 비교")
    ap.add_argument("--max-minutes", type=float, default=None, help="이 시간(분)이 지나면 새 조사를 멈추고 저장")
    ap.add_argument("--pilot", type=int, default=0, help="시험 운행: 범위 안에서 고르게 N곳만 조사 → 합격해야 본 실행 가능")
    ap.add_argument("--force", action="store_true", help="시험 운행 합격 없이 본 실행 (권장 안 함)")
    args = ap.parse_args()

    cfg = load_config()
    rc = {**DEFAULTS, **(cfg.get("research") or {})}
    rc["prices"] = {**DEFAULTS["prices"], **(rc.get("prices") or {})}
    rc["est"] = {**DEFAULTS["est"], **(rc.get("est") or {})}
    code = passcode()
    cand = read_json(RAW / "candidates.json")
    if not cand or not cand.get("rows"):
        raise SystemExit("data/raw/candidates.json 이 없습니다. 먼저 collect_apis.py --export-candidates 를 실행하세요.")
    rows = [r for r in cand["rows"] if r.get("lat") and r.get("src_id")]
    curated = cur.load(with_research=False)
    led = ledger.load(code)
    curated_all = ledger.apply([dict(c) for c in curated], led)        # 이미 AI로 확인한 가게도 '조사됨'으로 취급
    targets, stats = build_targets(args.scope, rows, curated_all, led, cfg, rc)
    est = averages(led, rc)
    usd_all, n_new, n_fill = estimate(targets, est)
    gate_msg = None
    if args.pilot:                                      # 시험 운행: 범위 전체에서 고르게 뽑음 (앞쪽만 뽑으면 한 동네 결과만 보게 됨)
        fills = [t for t in targets if t["kind"] == "fill"]
        news = [t for t in targets if t["kind"] == "new" and not t.get("drop")]
        k = min(len(fills), PILOT_FILL_MAX if news else args.pilot)
        work = fills[:k] + spread(news, args.pilot - k)
    else:
        work = targets[: args.limit] if args.limit else targets
        if not args.estimate:
            gate_msg = pilot_gate(led, args.scope, args.force)
    usd_run, _, _ = estimate(work, est)
    summary = [f"## AI 조사 — 범위 `{args.scope}`", "",
               f"- 대상: 새 가게 {n_new}곳(무료 거르기 후) · 빈 칸 채우기 {n_fill}곳 → 전체 예상 **${usd_all:.1f}**",
               f"- 이번 실행: {len(work)}곳 · 예상 ${usd_run:.2f} · 상한 ${args.budget:.2f}",
               f"- 단가 가정: 실존 확인 ${est['exist']:.3f} · 정밀 ${est['deep']:.3f} · 통과율 {est['survive']:.0%} · 빈 칸 ${est['fill']:.3f}",
               "- 제외·건너뜀: " + (", ".join(f"{k} {v}" for k, v in stats.items() if k not in ("새 가게", "빈 칸 채우기")) or "없음"), ""]
    log.info("\n".join(summary))
    if args.estimate:
        write_summary(summary + ["(견적만 — API 호출 없음, 0원)"] + pilot_status(led, args.scope))
        return
    if gate_msg:                                         # 시험 운행 합격 전에는 본 실행을 막음 (API 호출 0번)
        write_summary(summary + ["### ⛔ 본 실행을 시작하지 않았습니다 (사용 금액 0원)", f"- {gate_msg}"] + pilot_status(led, args.scope))
        log.error(gate_msg)
        sys.exit(3)                                      # 3 = 관문에서 막힘 (워크플로가 뒤 단계를 건너뜀)

    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY 가 없습니다 (GitHub Secrets).")
    api = Claude(key, rc)
    try:
        api.preflight(sorted({rc["collect_model"], rc["verify_model"]}))
    except ConfigError as e:
        raise SystemExit(f"설정 오류로 시작하지 않습니다(사용 금액 0에 가까움): {e}")
    runner = Runner(api, rc, load_rubric())
    lock = threading.Lock()
    state = {"reserved": 0.0, "stop": None, "done": 0, "cfg_err": 0, "new_n": 0, "new_found": 0, "err": 0}
    lines, cmp_rows, verdicts = [], [], collections.Counter()
    led.setdefault("items", {})
    budget = float(args.budget)
    cap = lambda t: 0.08 if t["kind"] == "new" else 0.06               # 한 곳 최대 예상(넉넉히) — 상한 넘기 전에 멈추는 기준
    compare_left = [args.compare]

    max_min = float(args.max_minutes if args.max_minutes is not None else rc.get("max_minutes", 320))
    t0 = now_kst()

    def run_one(t):
        with lock:
            if state["stop"]:
                return None
            if (now_kst() - t0).total_seconds() / 60 > max_min:
                state["stop"] = f"시간 상한 {max_min:.0f}분 도달 — 남은 곳은 다음 실행 때 이어서"
                return None
            if api.usd + state["reserved"] + cap(t) > budget:
                state["stop"] = state["stop"] or f"금액 상한 ${budget:.2f} 도달"
                return None
            state["reserved"] += cap(t)
            do_cmp = t["kind"] == "new" and not t.get("drop") and compare_left[0] > 0
            if do_cmp:
                compare_left[0] -= 1
        try:
            u0 = api.usd
            e = runner.new_place(t) if t["kind"] == "new" else runner.fill(t)
            e["usd"] = round(sum(e.get("usd_parts", {}).values()), 5)
            c = runner.compare(t) if do_cmp else None
            with lock:
                led["items"][t["key"]] = e
                state["done"] += 1
                ledger.save(led, code)                                   # 한 곳마다 저장
                state["cfg_err"] = 0
                if e.get("verdict") == "error":
                    state["err"] += 1
                if t["kind"] == "new" and e.get("verdict") != "filtered":
                    state["new_n"] += 1
                    state["new_found"] += e.get("verdict") in FOUND
                if not args.pilot and not state["stop"]:
                    trip = breaker(state)
                    if trip:
                        state["stop"] = trip
            return e, c, api.usd - u0
        except ConfigError as ex:
            with lock:
                state["cfg_err"] += 1
                log.warning("설정 오류(%s): %s", t["key"], ex)
                if state["cfg_err"] >= 3 or state["done"] == 0:
                    state["stop"] = f"설정 오류: {str(ex)[:120]}"
            return None
        except Stop as ex:
            with lock:
                state["stop"] = state["stop"] or str(ex)
            return None
        except Exception as ex:
            log.warning("조사 실패(%s): %s", t["key"], ex)
            return None
        finally:
            with lock:
                state["reserved"] -= cap(t)

    started = now_kst()
    with ThreadPoolExecutor(max_workers=max(1, int(rc["concurrency"]))) as ex:
        futs = {ex.submit(run_one, t): t for t in work}
        for f in as_completed(futs):
            res = f.result()
            if not res:
                continue
            e, c, du = res
            verdicts[e.get("verdict")] += 1
            nm = e.get("name")
            got = e.get("place") if e["kind"] == "new" else e.get("patch")
            info = (fmt_brief(got) if got else str(e.get("note") or "-")[:45]) if e["kind"] == "new" else \
                (", ".join(e.get("need") or []) + ("" if got else " · " + str(e.get("note") or "")[:35]))
            lines.append(f"| {nm} | {e['why']} | {e.get('verdict')} | {info} | ${e.get('usd', 0):.3f} |")
            if c is not None:
                cv = c.get("v") or {}
                cmp_rows.append(f"| {nm} | {e.get('verdict')} · {fmt_brief(e.get('place'))} · ${e.get('usd', 0):.3f} | "
                                f"{cv.get('verdict') if cv.get('same_store') else 'none'} · {fmt_brief(to_place(futs[f]['row'], cv, cv.get('_ev') or []) if cv else None)} · ${c['usd']:.3f} |")
            if state["done"] % 10 == 0:
                log.info("  진행 %d곳 · 누적 $%.3f · 검색 %d회", state["done"], api.usd, api.searches)

    led["usd_total"] = round(float(led.get("usd_total") or 0) + api.usd, 4)
    led.setdefault("runs", []).append({"at": started.isoformat(timespec="seconds"), "scope": args.scope, "places": state["done"],
                                       "usd": round(api.usd, 4), "searches": api.searches, "stop": state["stop"]})
    led["runs"] = led["runs"][-50:]
    ledger.save(led, code)
    res = [f"### 결과: {state['done']}곳 조사 · 실제 사용 **${api.usd:.3f}** (검색 {api.searches}회) · 장부 누적 ${led['usd_total']:.2f}",
           "- 판정: " + ", ".join(f"{k} {v}" for k, v in verdicts.most_common()),
           f"- 멈춘 이유: {state['stop']}" if state["stop"] else "- 계획한 대상을 모두 처리했습니다.", ""]
    if lines:
        res += ["| 가게 | 구분 | 판정 | 확인한 정보 | 비용 |", "|---|---|---|---|---|"] + sorted(lines)[:120]
    if args.pilot and state["done"]:
        run_items = [led["items"][t["key"]] for t in work if t["key"] in led["items"] and led["items"][t["key"]].get("checked") == started.date().isoformat()]
        parts = collections.defaultdict(list)
        for e in run_items:
            for k2, v2 in (e.get("usd_parts") or {}).items():
                parts[k2].append(v2)
        real = dict(est)
        for k2 in ("exist", "deep", "fill"):
            if parts[k2]:
                real[k2] = sum(parts[k2]) / len(parts[k2])
        ex_n = len(parts["exist"])
        if ex_n:
            real["survive"] = len(parts["deep"]) / ex_n
        if ex_n < 5:                                  # 표본이 적으면 통과율은 기본값(60%)으로 계산 (0%로 계산하면 비용이 너무 낮게 나옴)
            real["survive"] = est["survive"]
        rest = [t for t in targets if t["key"] not in led["items"]]
        u_rest, n_new_r, n_fill_r = estimate(rest, real)
        u_hi = n_new_r * (real["exist"] + max(real["survive"], 0.7) * real["deep"]) + n_fill_r * real["fill"]
        pv = judge_pilot(run_items)
        pv.update(at=started.isoformat(timespec="seconds"), usd=round(api.usd, 4), est_rest=round(u_rest, 2),
                  est_hi=round(u_hi, 2), n_rest_new=n_new_r, n_rest_fill=n_fill_r)
        led.setdefault("pilot", {})[args.scope] = pv
        ledger.save(led, code)
        budget_hint = max(1, int(u_hi * 1.15 + 0.999))
        res += ["", "### 시험 운행 판정: " + ("✅ 합격 — 본 실행(mode: research) 가능" if pv["pass"] else "❌ 불합격 — 본 실행이 막혀 있습니다"),
                f"- 새 가게 {pv['new_n']}곳 중 인터넷에서 확인 {pv['new_found']}곳({pv['found_rate']:.0%}) · 실제 매장 {pv['new_real']}곳 · 오류 {pv['err']}곳"
                + (f" · 빈 칸 채우기 {pv['fill_n']}곳 중 성공 {pv['fill_ok']}곳" if pv["fill_n"] else ""),
                *[f"- {x}" for x in pv["reasons"]],
                f"- 실제 단가: 실존 확인 ${real['exist']:.4f} · 정밀 조사 ${real['deep']:.4f} · 빈 칸 채우기 ${real['fill']:.4f} · 통과율 {real['survive']:.0%}",
                f"- 남은 대상(범위 `{args.scope}`): 새 가게 {n_new_r}곳 · 빈 칸 채우기 {n_fill_r}곳 → 예상 **${u_rest:.1f} ~ ${u_hi:.1f}**",
                (f"- 본 실행 권장 입력: research_scope `{args.scope}` · research_limit `0` · research_budget `{budget_hint}`" if pv["pass"]
                 else "- 고칠 점을 확인한 뒤 시험 운행을 다시 하세요. 이미 조사한 곳은 다시 돈을 쓰지 않습니다."),
                "- 표에서 '실제 매장(real)'으로 나온 곳 2~3개를 지도 앱으로 직접 확인해 보세요."]
    if cmp_rows:
        res += ["", "### 비교 시험: Haiku 수집 + Sonnet 검증 vs Sonnet 혼자", "| 가게 | Haiku+Sonnet | Sonnet 혼자 |", "|---|---|---|"] + cmp_rows
    log.info("\n".join(res[:3]))
    write_summary(summary + res)
    if state["stop"] and state["stop"].startswith("설정 오류") and state["done"] == 0:
        sys.exit(1)


def write_summary(lines: list[str]) -> None:
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    text = "\n".join(lines) + "\n"
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(text)
    (RAW / "research_report.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
