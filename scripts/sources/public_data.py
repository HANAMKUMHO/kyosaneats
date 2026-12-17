"""공공데이터포털 — 행정안전부_식품_일반음식점 조회서비스 (식당 목록·위치·영업상태).

  https://apis.data.go.kr/1741000/general_restaurants/info
  - 개방자치단체코드(cond[OPN_ATMY_GRP_CD::EQ]) 지정 필수 (없으면 전국 조회로 매우 느림)
  - 영업상태코드 01 = 영업/정상 → 영업 중인 곳만 받음 (폐업한 곳은 목록에서 빠지므로 '폐업 의심'으로 감지)
  - 좌표: 보정계수 없는 Bessel 중부원점 TM(EPSG:5174) → WGS84 위경도 변환
  - 응답이 느림(100건당 수십 초) → 긴 대기시간·재시도
  - 공공데이터라 결과 저장·가공 이용 가능 (카카오 API처럼 저장 제한 없음)

응답 항목 이름이 일부 다르게 와도 동작하도록 후보 이름을 차례로 찾는다.
"""
from __future__ import annotations

import re
import urllib.parse

from pyproj import Transformer

from common import Http, log, sha1

URL = "https://apis.data.go.kr/1741000/general_restaurants/info"
_TO_WGS = Transformer.from_crs("EPSG:5174", "EPSG:4326", always_xy=True)

KEYS = {
    "id": ["MNG_NO", "mgtNo", "관리번호"],
    "name": ["BPLC_NM", "bplcNm", "사업장명"],
    "road": ["ROAD_NM_ADDR", "rdnWhlAddr", "도로명전체주소", "도로명주소"],
    "lot": ["LOTNO_ADDR", "siteWhlAddr", "소재지전체주소", "지번주소"],
    "x": ["CRD_INFO_X", "x", "좌표정보X", "좌표정보(X)"],
    "y": ["CRD_INFO_Y", "y", "좌표정보Y", "좌표정보(Y)"],
    "cat": ["BZSTAT_SE_NM", "uptaeNm", "업태구분명"],
    "status_cd": ["SALS_STTS_CD", "trdStateGbn", "영업상태코드"],
    "status_nm": ["DTL_SALS_STTS_NM", "SALS_STTS_NM", "dtlStateNm", "trdStateNm", "영업상태명"],
    "phone": ["TELNO", "SITE_TELNO", "siteTel", "전화번호"],
    "permit": ["LCPMT_YMD", "apvPermYmd", "인허가일자"],
}

# 업태구분 → 화면 대분류
CAT_MAP = [
    (("한식", "식육", "숯불", "탕류", "보신", "냉면", "김밥", "도시락", "백반", "국밥"), "한식"),
    (("중국", "중식"), "중식"),
    (("일식", "회", "복어", "초밥"), "일식"),
    (("경양식", "패밀리", "양식", "레스토랑", "뷔페"), "양식"),
    (("분식",), "분식"),
    (("호프", "통닭", "치킨", "소주방", "정종", "대포"), "주점"),
    (("외국", "인도", "태국", "베트남"), "아시아"),
]


def _get(item: dict, field: str):
    for k in KEYS[field]:
        v = item.get(k)
        if v not in (None, ""):
            return v
    return None


def _find_items(obj) -> list[dict]:
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            return obj
        for x in obj:
            found = _find_items(x)
            if found:
                return found
    elif isinstance(obj, dict):
        for v in obj.values():
            found = _find_items(v)
            if found:
                return found
    return []


def _find_total(obj) -> int | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in ("totalcount", "total_count", "totcnt"):
                try:
                    return int(v)
                except (TypeError, ValueError):
                    pass
            t = _find_total(v)
            if t is not None:
                return t
    elif isinstance(obj, list):
        for x in obj:
            t = _find_total(x)
            if t is not None:
                return t
    return None


def to_wgs84(x, y) -> tuple[float, float] | None:
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (100000 < fx < 400000 and 100000 < fy < 700000):
        return None
    lng, lat = _TO_WGS.transform(fx, fy)
    return lat, lng


def main_category(raw: str) -> str:
    for keys, label in CAT_MAP:
        if any(k in raw for k in keys):
            return label
    return "기타"


def standardize(item: dict) -> dict | None:
    """공공데이터 1건 → 수집 공통 형식. 위치·이름 없으면 제외."""
    name = str(_get(item, "name") or "").strip()
    pos = to_wgs84(_get(item, "x"), _get(item, "y"))
    if not name or not pos:
        return None
    status = f"{_get(item, 'status_cd') or ''} {_get(item, 'status_nm') or ''}"
    if any(w in status for w in ("폐업", "휴업", "취소", "말소")):
        return None
    road, lot = str(_get(item, "road") or ""), str(_get(item, "lot") or "")
    raw_id = str(_get(item, "id") or "")
    pid = re.sub(r"[^A-Za-z0-9_-]", "", raw_id)[:40] or sha1(name + "|" + (road or lot))[:16]
    cat_raw = str(_get(item, "cat") or "")
    return {
        "pid": pid, "name": name, "cat_raw": cat_raw, "cat_main": main_category(cat_raw + " " + name),
        "road": road, "lot": lot, "lat": pos[0], "lng": pos[1],
        "phone": str(_get(item, "phone") or "").strip() or None,
        "permit": str(_get(item, "permit") or "")[:10],
    }


class PublicRestaurants:
    def __init__(self, service_key: str, http: Http, cfg: dict):
        if not service_key:
            raise SystemExit("DATA_GO_KR_KEY(공공데이터포털 인증키)가 없습니다.")
        self.key = urllib.parse.unquote(str(service_key))   # Encoding 형태(%2B 등)로 넣어도 동작
        self.http = http
        self.pd = cfg["public_data"]

    def fetch(self, region_code: str) -> list[dict]:
        rows, page, total = [], 1, None
        size = int(self.pd.get("page_size", 100))
        while page <= int(self.pd.get("max_pages", 400)):
            params = {"serviceKey": self.key, "pageNo": page, "numOfRows": size, "returnType": "json",
                      "cond[OPN_ATMY_GRP_CD::EQ]": region_code}
            if self.pd.get("only_open", True):
                params["cond[SALS_STTS_CD::EQ]"] = "01"
            r = self.http.get_json(URL, "public_data", params=params, timeout=(20, 180))   # 연결 20초·응답 180초
            items = _find_items(r)
            if total is None:
                total = _find_total(r)
                log.info("공공데이터(%s): 전체 %s건 — 응답이 느려 수 분~수십 분 걸릴 수 있음", region_code, total)
            if not items:
                if page == 1:
                    msg = str(r)[:300]
                    raise SystemExit(f"공공데이터 응답에 목록이 없습니다. 인증키·활용신청·지역코드를 확인하세요: {msg}")
                break
            rows.extend(items)
            if len(items) < size or (total and len(rows) >= total):
                break
            if page % 10 == 0:
                log.info("  공공데이터 %d건 수신", len(rows))
            page += 1
        return rows

    def all(self) -> list[dict]:
        out, seen = [], set()
        for code in self.pd["region_codes"]:
            raw = self.fetch(str(code))
            std = [s for s in (standardize(x) for x in raw) if s]
            region_word = self.pd.get("region_check", {}).get(str(code))
            if region_word and std and not any(region_word in (s["road"] + s["lot"]) for s in std[:50]):
                raise SystemExit(f"지역코드 {code} 결과에 '{region_word}' 주소가 없습니다. config/site.yml 의 region_codes 를 확인하세요.")
            for s in std:
                if s["pid"] not in seen:
                    seen.add(s["pid"])
                    out.append(s)
        log.info("공공데이터 영업 중 일반음식점: %d곳 (좌표 있는 곳)", len(out))
        return out


# ════════════════════════════════════════════════════════════
#  행정안전부_생활_골프장 조회서비스 (골프장 인허가 · 좌표) — 같은 인증키, 활용신청 자동승인
#  https://apis.data.go.kr/1741000/golf_courses/info
# ════════════════════════════════════════════════════════════
GOLF_URL = "https://apis.data.go.kr/1741000/golf_courses/info"


def _golf_extra(item: dict) -> dict:
    """항목 이름이 확정되지 않은 값(홀 수·회원제 구분)을 값 모양으로 찾는다."""
    holes, typ = None, None
    for k, v in item.items():
        ku, sv = str(k).upper(), str(v or "")
        if holes is None and ("HOLE" in ku or "홀" in str(k)):
            m = re.search(r"\d+", sv)
            if m and 9 <= int(m.group()) <= 99:
                holes = int(m.group())
        if typ is None:
            for w in ("대중제", "회원제", "비회원제"):
                if w in sv:
                    typ = "대중제" if w == "비회원제" else w
    return {"holes": holes, "type": typ}


def public_golf_courses(service_key: str, http: Http, pages: int = 15) -> list[dict]:
    """전국 영업 중 골프장 → [{name, road, lot, lat, lng, holes, type}]. 실패하면 빈 목록."""
    key = urllib.parse.unquote(str(service_key))
    out, page = [], 1
    while page <= pages:
        params = {"serviceKey": key, "pageNo": page, "numOfRows": 100, "returnType": "json", "cond[SALS_STTS_CD::EQ]": "01"}
        r = http.get_json(GOLF_URL, "public_golf", params=params, timeout=180)
        items = _find_items(r)
        if not items:
            if page == 1:
                log.warning("골프장 인허가 응답에 목록이 없습니다(활용신청 확인): %s", str(r)[:200])
            break
        for it in items:
            s = standardize(it)
            if s:
                out.append({**{k: s[k] for k in ("name", "road", "lot", "lat", "lng")}, **_golf_extra(it)})
        if len(items) < 100:
            break
        page += 1
    return out
