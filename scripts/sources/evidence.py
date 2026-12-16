"""웹 본문 → LLM 입력용 발췌. 동명 식당 걸러내기, 광고 표식 판정, 키워드 문장 추출.

원문은 실행 중 메모리·임시 폴더에서만 사용하고 결과 파일에는 남기지 않는다.
"""
from __future__ import annotations

import re

AD_MARKERS = [
    "소정의 원고료", "원고료를", "원고료 를", "체험단", "협찬", "제공받아", "제공 받아", "제공받았", "지원받아", "지원 받아",
    "업체로부터", "광고 포함", "유료광고", "유료 광고", "서포터즈", "레뷰", "리뷰노트", "디너의여왕", "강남맛집",
    "영수증 리뷰 이벤트", "리뷰 이벤트", "리뷰이벤트", "#협찬", "#광고",
]
OWN_MARKERS = ["내돈내산", "내 돈 내 산", "내돈 내산", "자비로", "직접 결제"]
KEYWORDS = [
    "원", "가격", "메뉴", "주차", "웨이팅", "대기", "줄", "양", "맛", "국물", "반찬", "김치", "리필", "무한",
    "친절", "불친절", "사장", "위생", "깨끗", "청결", "화장실", "룸", "단체", "회식", "점심", "혼밥", "예약",
    "브레이크", "영업", "휴무", "빨리", "빠르", "늦", "오래", "작업복", "가성비", "비싸", "저렴", "재방문", "또 가",
]
PRICE_RE = re.compile(r"\d{1,3}(?:,\d{3})+\s*원|\d+(?:\.\d+)?\s*만\s*원|\b\d{4,6}\s*원")
DATE_RE = re.compile(r"(20\d{2})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})")
SPLIT_RE = re.compile(r"(?<=[.!?。~])\s+|\n+")
BRANCH_RE = re.compile(r"\s*(본점|[가-힣A-Za-z0-9]{1,8}점)$")


def has_ad_marker(text: str) -> bool:
    t = str(text or "")
    return any(m in t for m in AD_MARKERS)


def has_own_marker(text: str) -> bool:
    t = str(text or "")
    return any(m in t for m in OWN_MARKERS)


def core_name(name: str) -> str:
    """지점명 제거 + 공백 제거 (예: '가상 순대국 하남점' → '가상순대국')."""
    n = BRANCH_RE.sub("", str(name or "").strip())
    return re.sub(r"\s+", "", n or str(name or ""))


def is_relevant(text: str, name: str, locality_tokens: list[str]) -> bool:
    """본문에 상호와 지역명이 함께 나와야 같은 식당으로 인정 (동명 식당 배제)."""
    t = str(text or "")
    compact = re.sub(r"\s+", "", t)
    if core_name(name) not in compact:
        return False
    return any(tok in t for tok in locality_tokens)


def find_date(text: str) -> str | None:
    for y, m, d in DATE_RE.findall(str(text or "")[:4000]):
        mi, di = int(m), int(d)
        if 1 <= mi <= 12 and 1 <= di <= 31:
            return f"{y}-{mi:02d}-{di:02d}"
    return None


def excerpt(text: str, max_chars: int) -> str:
    """가격이 적힌 문장을 먼저, 그다음 키워드 문장을 골라 max_chars 이내로 이어 붙임
    (긴 글에서 메뉴판 가격이 뒤쪽에 있어도 잘리지 않게)."""
    sents, seen = [], set()
    for s in SPLIT_RE.split(str(text or "")):
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) < 6 or len(s) > 300 or s in seen:
            continue
        seen.add(s)
        sents.append(s)
    price = [s for s in sents if PRICE_RE.search(s)]
    other = [s for s in sents if not PRICE_RE.search(s) and any(k in s for k in KEYWORDS)]
    out, size = [], 0
    for s in price[:12] + other:
        if size + len(s) + 3 > max_chars:
            continue
        out.append(s)
        size += len(s) + 3
    return " / ".join(out)


def has_price(text: str) -> bool:
    return bool(PRICE_RE.search(str(text or "")))


def domain_of(url: str) -> str:
    m = re.match(r"https?://([^/]+)", str(url or ""))
    return m.group(1).lower() if m else ""
