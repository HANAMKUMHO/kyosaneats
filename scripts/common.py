"""공통 유틸: 설정 로드, 경로, HTTP, 거리 계산, JSON 입출력."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import time
from pathlib import Path
from typing import Any

import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RAW = DATA / "raw"
CONFIG = ROOT / "config"
SCRIPTS = ROOT / "scripts"
KST = dt.timezone(dt.timedelta(hours=9))
SCHEMA_VERSION = "1.0"

log = logging.getLogger("guide")


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def month_str(d: dt.datetime | None = None) -> str:
    return (d or now_kst()).strftime("%Y-%m")


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(mock: bool = False) -> dict:
    cfg = yaml.safe_load((CONFIG / "site.yml").read_text(encoding="utf-8"))
    private = os.environ.get("SITE_PRIVATE_YML", "").strip()
    if private and not mock:
        cfg = deep_merge(cfg, yaml.safe_load(private) or {})
    if mock:
        cfg = deep_merge(cfg, cfg.get("mock", {}))
    return cfg


def norm_code(code: str) -> str:
    """현장 코드 정규화 — 대소문자·공백·하이픈 무시 (Apps Script·화면과 동일 규칙)."""
    return re.sub(r"[\s\-]", "", str(code or "")).upper()


def passcode() -> str:
    code = norm_code(os.environ.get("SITE_PASSCODE", ""))
    if len(code) < 4:
        raise SystemExit("SITE_PASSCODE 환경변수(GitHub Secret)가 없거나 4자 미만입니다.")
    return code


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def estimate_drive_min(dist_m: float, cfg: dict) -> float:
    d = cfg["drive_estimate"]
    road_km = dist_m * d["road_factor"] / 1000
    return round(d["overhead_min"] + road_km / d["speed_kmh"] * 60, 1)


def home_points(cfg: dict) -> list[tuple[float, float]]:
    """숙소 기준점 — points(여러 오피스텔)가 있으면 그 목록, 없으면 역 한 점."""
    h = cfg.get("home_station") or {}
    pts = [(float(p[0]), float(p[1])) for p in h.get("points") or [] if len(p) >= 2]
    return pts or ([(float(h["lat"]), float(h["lng"]))] if h.get("lat") else [])


def walk_min_to_home(lat: float, lng: float, cfg: dict) -> int | None:
    """가장 가까운 숙소에서 걸어서 몇 분 (직선거리 × 보정 ÷ 걷는 속도)."""
    h = cfg.get("home_station") or {}
    pts = home_points(cfg)
    if not pts:
        return None
    d = min(haversine_m(a, b, lat, lng) for a, b in pts)
    return round(d * h.get("road_factor", 1.25) / h.get("m_per_min", 70))


def zone_for(drive_min: float, zones: list[dict]) -> int | None:
    for z in zones:
        if drive_min <= z["max_drive_min"]:
            return z["id"]
    return None


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, obj: Any, compact: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(obj, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


class Http:
    """재시도·속도 조절이 들어간 HTTP 클라이언트. 호출 수를 집계."""

    def __init__(self, min_interval: float = 0.05, retries: int = 4):
        self.s = requests.Session()
        self.min_interval = min_interval
        self.retries = retries
        self._last = 0.0
        self.calls: dict[str, int] = {}

    def _wait(self) -> None:
        gap = time.time() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last = time.time()

    def request(self, method: str, url: str, tag: str, **kw) -> dict:
        kw.setdefault("timeout", 30)
        err: Exception | None = None
        for attempt in range(self.retries):
            self._wait()
            self.calls[tag] = self.calls.get(tag, 0) + 1
            try:
                r = self.s.request(method, url, **kw)
                if r.status_code in (429, 500, 502, 503, 504, 529):
                    raise requests.HTTPError(f"{r.status_code} {r.text[:200]}")
                if r.status_code >= 400:
                    raise RuntimeError(f"{tag} HTTP {r.status_code}: {r.text[:300]}")
                return r.json() if r.content else {}
            except RuntimeError:
                raise
            except Exception as e:  # 네트워크·일시 오류 → 재시도
                err = e
                time.sleep(min(30, 2 ** attempt * 1.5))
        raise RuntimeError(f"{tag} 요청 실패: {err}")

    def get_json(self, url: str, tag: str, **kw) -> dict:
        return self.request("GET", url, tag, **kw)

    def post_json(self, url: str, tag: str, **kw) -> dict:
        return self.request("POST", url, tag, **kw)

    def get_text(self, url: str, tag: str, **kw) -> str:
        kw.setdefault("timeout", 60)
        self._wait()
        self.calls[tag] = self.calls.get(tag, 0) + 1
        r = self.s.get(url, **kw)
        r.raise_for_status()
        return r.text


def place_query(name: str) -> str:
    """지도 앱 가게 검색어: 가게 이름 + 하남 (동 이름을 앞에 붙이면 '동네 맛집' 목록이 뜨는 경우가 있어 뒤에 시 이름만)."""
    n = re.sub(r"\s*\([^)]*\)\s*", " ", name).strip()
    return n if "하남" in n else f"{n} 하남"
