"""맛 근거 지표 — 점심·회식 '맛' 점수에 더하는 외부 신호 (최대 +8점).

  평판   (최대 4) : 다코점수, 별점×평가 인원(인원이 적으면 평균 4.0 쪽으로 보정)
  재방문 (최대 2) : 또간집·단골·N번 이상 방문 / 웨이팅·만석·재료 소진
  전문성 (최대 1) : 직접 반죽·자가제면·직접 우려낸 육수·숙성·참숯 직화 등
  인증   (최대 2) : 블루리본(리본 수)·백년가게 +2, 블루리본 Pick·모범음식점·맛 프로그램·다코숨은맛집 +1
  업력   (최대 2) : 공공데이터 인허가일자(또는 yml since) 기준 10년 +1, 20년 +2
  감점           : 최근 맛 변화·양 줄어듦 언급 −1씩, 3명 이상 평가 보정 별점 3.7 미만 −1
  프랜차이즈     : 블루리본·백년가게가 없으면 가점 1점까지

근거는 config/taste_signals.yml(사람이 확인한 숫자·인증), config/certs/*.csv(지자체 지정 목록 원본),
조사·판정 글(요약)에서 찾는다. S(3스타)는 verified() 가 참일 때만 준다.
"""
from __future__ import annotations

import csv
import datetime
import re

import yaml

from common import CONFIG
from sources.evidence import core_name

PATH = CONFIG / "taste_signals.yml"
PICKS = CONFIG / "local_picks.yml"       # 임직원 추천 (하남 거주 임직원이 고른 집, 추천인 비공개)
CERT_DIR = CONFIG / "certs"
# config/certs/ 에 넣은 CSV 파일 이름 → 인증 이름 (공공데이터포털에서 받은 파일을 그대로 넣으면 됨)
CERT_FILES = [("착한가격", "착한가격업소"), ("goodprice", "착한가격업소"), ("모범", "모범음식점"),
              ("백년", "백년가게"), ("위생등급", "위생등급"), ("hygiene", "위생등급")]
NAME_COLS = ("업소명", "상호", "상호명", "업체명", "사업장명", "가게명", "BSSH_NM")
ADDR_COLS = ("도로명주소", "소재지", "주소", "소재지도로명주소", "업소주소", "ADDR")
GRADE_COLS = ("위생등급", "등급", "지정등급", "HG_ASGN_LV")
TASTE_CERTS = ("블루리본", "백년가게", "모범음식점")     # 맛 검증으로 치는 인증 (착한가격·위생등급은 가격·위생 근거)
PRIOR, PRIOR_N = 4.0, 5          # 별점 보정: 평가 5명분의 4.0점을 섞는다

RATING = re.compile(r"(\d\.\d)\s*\((\d+)명")
DC = re.compile(r"다(?:이닝)?코(?:드)?\s*(?:점수)?\s*(\d{2})점|(\d{2})점\s*·?\s*(?:다코|다이닝코드)|·\s*(\d{2})점")
REPEAT = re.compile(r"또간집|단골|\d+\s*번\s*이상|재방문|N차|\d+년\s*(?:넘게|째|이상)?\s*(?:단골|꾸준히|다닌)|10년 단골")
QUEUE = re.compile(r"웨이팅|줄\s*(?:서|김|길)|대기(?:표|가)?|만석|재료\s*소진|조기\s*(?:마감|품절)|품절|오픈런")
CRAFT = re.compile(r"직접\s*(?:반죽|우려|만든|끓|뽑|담근|빚|굽|볶)|수제|자가제면|당일\s*(?:끓|한정|도축)|손칼국수|손만두|생면|숙성|참숯|장작|전문점")
MEDIA = re.compile(r"생생정보통|생방송\s*투데이|식신로드|전현무계획|먹을텐데|백반기행|수요미식회|맛있는\s*녀석들|생활의\s*달인|VJ특공대|줄 서는 식당|6시 내고향")
CERT_TXT = re.compile(r"블루리본|백년가게|모범음식점|착한가격업소")


def load() -> dict[str, dict]:
    if not PATH.exists():
        return {}
    doc = yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}
    return {core_name(k): (v or {}) for k, v in (doc.get("places") or {}).items()}


_PICKS: dict | None = None


def picks() -> dict[str, dict]:
    global _PICKS
    if _PICKS is None:
        doc = yaml.safe_load(PICKS.read_text(encoding="utf-8")) if PICKS.exists() else {}
        _PICKS = {core_name(k): (v or {}) for k, v in ((doc or {}).get("places") or {}).items()}
    return _PICKS


def _text(p: dict, a: dict | None) -> str:
    cur = p.get("curated") or {}
    parts = [cur.get("summary", ""), *((a or {}).get("pros") or []), *((a or {}).get("keywords") or []),
             *[t.get("text", "") if isinstance(t, dict) else str(t) for t in (a or {}).get("tips") or []]]
    return " ".join(str(x) for x in parts if x)


_CERT_TABLE: dict | None = None


def _road(addr: str) -> str:
    m = re.search(r"([가-힣0-9]+(?:로|길))\s*\d", addr or "")
    return m.group(1) if m else ""


def load_cert_files() -> dict[str, list[dict]]:
    """config/certs/*.csv → {가게 이름: [{cert, road, grade}]}. 인코딩·열 이름이 달라도 읽는다."""
    global _CERT_TABLE
    if _CERT_TABLE is not None:
        return _CERT_TABLE
    out: dict[str, list[dict]] = {}
    for f in sorted(CERT_DIR.glob("*.csv")) if CERT_DIR.exists() else []:
        cert = next((c for k, c in CERT_FILES if k in f.stem), None)
        if not cert:
            continue
        raw = f.read_bytes()
        text = next((raw.decode(enc) for enc in ("utf-8-sig", "cp949", "euc-kr") if _decodes(raw, enc)), "")
        for row in csv.DictReader(text.splitlines()):
            row = {str(k).strip(): (v or "").strip() for k, v in row.items() if k}
            name = next((row[c] for c in NAME_COLS if row.get(c)), "")
            addr = next((row[c] for c in ADDR_COLS if row.get(c)), "")
            if not name or (addr and "하남" not in addr and "하남" not in f.stem):
                continue
            grade = next((row[c] for c in GRADE_COLS if row.get(c)), "")
            out.setdefault(core_name(name), []).append({"cert": cert, "road": _road(addr), "grade": grade})
    _CERT_TABLE = out
    return out


def _decodes(raw: bytes, enc: str) -> bool:
    try:
        raw.decode(enc)
        return True
    except UnicodeDecodeError:
        return False


def years_open(p: dict, row: dict, today: datetime.date | None = None) -> int | None:
    """업력(년). 공공데이터 인허가일자(p['permit'])와 수동 입력 since(개업 연도) 중 이른 쪽."""
    today = today or datetime.date.today()
    yrs = []
    m = re.match(r"(19|20)\d{2}", str(p.get("permit") or "").replace("-", ""))
    if m:
        yrs.append(int(m.group(0)))
    if row.get("since"):
        try:
            yrs.append(int(str(row["since"])[:4]))
        except ValueError:
            pass
    yrs = [y for y in yrs if 1950 <= y <= today.year]
    return today.year - min(yrs) if yrs else None


def collect(p: dict, a: dict | None, table: dict[str, dict]) -> dict:
    """식당 하나의 맛 근거를 모은다 (점수는 bonus()에서)."""
    row = dict(table.get(core_name(p["name"])) or {})
    txt = _text(p, a)
    if row.get("rating") is None:
        m = RATING.search(txt)
        if m:
            row["rating"], row["n"] = float(m.group(1)), int(m.group(2))
    if row.get("dc") is None:
        m = DC.search(txt)
        if m:
            v = int(next(g for g in m.groups() if g))
            if 40 <= v <= 99:
                row["dc"] = v
    certs = list(row.get("certs") or [])
    hy_grade = str(row.get("hygiene") or "")       # 수동 입력: 매우우수 / 우수 / 좋음
    road = _road(p.get("address") or "")
    for hit in load_cert_files().get(core_name(p["name"]), []):
        if hit["road"] and road and hit["road"] != road:
            continue                                  # 같은 이름 다른 지점
        if hit["cert"] == "위생등급":
            hy_grade = hit["grade"] or "우수"
        elif hit["cert"] not in certs:
            certs.append(hit["cert"])
    for c in CERT_TXT.findall(txt):
        if c == "블루리본" and not any(x.startswith("블루리본") for x in certs):
            certs.append("블루리본Pick" if "Pick" in txt else "블루리본1")
        elif c != "블루리본" and c not in certs:
            certs.append(c)
    media = list(dict.fromkeys(list(row.get("media") or []) + MEDIA.findall(txt)))
    pk = picks().get(core_name(p["name"]))
    return {"pick": {"stars": int(pk.get("stars") or 0), "note": str(pk.get("note") or ""), "area": str(pk.get("area") or "")} if pk else None,
            "dc": row.get("dc"), "rating": row.get("rating"), "n": row.get("n"), "certs": certs, "media": media,
            "tags": list(row.get("tags") or []), "years": years_open(p, row),
            "hygiene_grade": hy_grade,
            "repeat": bool(REPEAT.search(txt)), "queue": bool(QUEUE.search(txt)), "craft": bool(CRAFT.search(txt)),
            "chain": bool(re.search(r"프랜차이즈|체인|가맹", txt)),
            "decline": [f for f in (a or {}).get("flags") or [] if (f.get("code") if isinstance(f, dict) else f) in ("QUALITY_DOWN", "PORTION_DOWN")]}


def verified(s: dict) -> bool:
    """S(3스타) 자격: 외부 점수·맛 인증·방송·맛집 큐레이션·업력 10년+ 중 하나 이상."""
    taste_cert = any(c.startswith(TASTE_CERTS) for c in s["certs"])
    return bool(s["dc"] is not None or s["rating"] is not None or taste_cert or s["media"] or s["tags"]
                or (s.get("years") or 0) >= 10 or bool(s.get("pick")))


def bonus(s: dict) -> tuple[int, list[str]]:
    """맛 가점(0~8)과 화면에 보여줄 근거 문구."""
    why = []
    rep = 0
    low = 0
    if s["dc"] is not None:
        d = s["dc"]
        rep = 4 if d >= 80 else 3 if d >= 75 else 2 if d >= 68 else 1 if d >= 60 else 0
        why.append(f"다코점수 {d}점")
    if s["rating"] is not None:
        n = int(s["n"] or 2)                        # 인원 표시가 없으면 2명으로 본다
        adj = (s["rating"] * n + PRIOR * PRIOR_N) / (n + PRIOR_N)
        rp = 3 if adj >= 4.45 else 2 if adj >= 4.3 else 1 if adj >= 4.15 else 0
        if n >= 30 and s["rating"] >= 4.4:
            rp += 1                                 # 평가 30명 이상이 4.4점 넘게 준 집
        rep = max(rep, rp)
        if n >= 3 and adj < 3.7:
            low = 1                                 # 3명 이상이 낮게 준 집은 1점 감점
        why.append(f"별점 {s['rating']}" + (f"({s['n']}명)" if s.get("n") else "") + (" · 낮은 편" if low else ""))
    rep = min(rep, 4)
    beh = (1 if s["repeat"] else 0) + (1 if s["queue"] else 0)
    if s["repeat"]:
        why.append("재방문·단골 후기")
    if s["queue"]:
        why.append("웨이팅·조기 품절")
    craft = 1 if s["craft"] else 0
    if craft:
        why.append("직접 만드는 메뉴")
    cert = 0
    for c in s["certs"]:
        if c.startswith("블루리본") and c != "블루리본Pick" or c == "백년가게":
            cert += 2
        elif c in ("블루리본Pick", "모범음식점"):
            cert += 1
    cert += 1 if s["media"] else 0
    cert += 1 if "다코숨은맛집" in s["tags"] else 0
    cert = min(cert, 2)
    why += [c.replace("블루리본Pick", "블루리본 Pick").replace("블루리본1", "블루리본 1개").replace("블루리본2", "블루리본 2개")
            .replace("블루리본3", "블루리본 3개") for c in s["certs"]]
    why += [f"방송: {m}" for m in s["media"][:2]] + [t for t in s["tags"]]
    yrs = s.get("years")
    age = 2 if yrs is not None and yrs >= 20 else 1 if yrs is not None and yrs >= 10 else 0
    if age:
        why.append(f"업력 {yrs}년")
    minus = len(s["decline"])
    if minus:
        why.append("최근 맛·양 변화 언급")
    pick = 0
    if s.get("pick"):
        st = s["pick"]["stars"]
        pick = 3 if st >= 2 else 2 if st == 1 else 1
        why.insert(0, ("임직원 강력 추천" if st >= 2 else "임직원 추천 · 가성비" if st == 1 else "임직원 추천")
                   + (f" — {s['pick']['note']}" if s["pick"]["note"] else ""))
    total = rep + beh + craft + cert + age + pick - minus - low
    if s.get("chain") and not s.get("pick") and not any(c.startswith("블루리본") or c == "백년가게" for c in s["certs"]):
        total = min(total, 1)                       # 프랜차이즈는 본사 표준 맛 — 지역 근거가 강하지 않으면 가점 1점까지
        why.append("프랜차이즈(가점 제한)")
    return max(0, min(8, total)), why


def badges(s: dict) -> list[str]:
    out = []
    if s.get("pick"):
        out.append("LOCAL_PICK2" if s["pick"]["stars"] >= 2 else "LOCAL_PICK")
    if any(c.startswith("블루리본") and c != "블루리본Pick" for c in s["certs"]):
        out.append("BLUERIBBON")
    elif "블루리본Pick" in s["certs"]:
        out.append("BLUEPICK")
    if "백년가게" in s["certs"]:
        out.append("CENTURY")
    if "모범음식점" in s["certs"]:
        out.append("MOBUM")
    g = s.get("hygiene_grade") or ""
    if g:
        out.append("HYG_A" if "매우" in g else "HYG_C" if "좋음" in g else "HYG_B")
    if "착한가격업소" in s["certs"]:
        out.append("GOODPRICE")
    if s["media"]:
        out.append("MEDIA")
    return out


def hygiene_plus(s: dict) -> int:
    """위생 점수 가점: 모범음식점 +1, 착한가격업소(위생·청결 심사 포함) +1, 위생등급 매우우수 +2 / 우수·좋음 +1. 최대 2."""
    g = s.get("hygiene_grade") or ""
    pt = (1 if "모범음식점" in s["certs"] else 0) + (1 if "착한가격업소" in s["certs"] else 0)
    pt += 2 if "매우" in g else 1 if g else 0
    return min(pt, 2)
