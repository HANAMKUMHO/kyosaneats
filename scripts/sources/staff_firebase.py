"""직원 평가 백엔드 — Firebase(Firestore + 익명 로그인). 기본 꺼짐.

켜는 법
1. Firebase 콘솔에서 프로젝트·익명 로그인·Firestore 생성 (docs/firebase-setup.md)
2. config/site.yml  staff_firebase.api_key · project_id 입력
3. Firestore 규칙 탭에 scripts/make_firestore_rules.py 로 만든 규칙 붙여넣기

저장 위치: sites/{space}/reviews/{place_id}_{uid}  ·  sites/{space}/fixes/{자동}
space 는 현장 코드에서 PBKDF2 로 만든 32자 값 — 코드를 아는 사람(앱·배치)만 경로를 안다.
앱에는 암호화된 가이드 데이터(meta.staff_fb)로 전달된다.
Secret 추가 없음: 배치는 SITE_PASSCODE 로 space 를 계산하고, 익명 로그인으로 읽는다.
"""
from __future__ import annotations

import hashlib

from common import Http, log, norm_code

SALT = b"bab-staff-space-v1"
EMPTY = {"reviews": [], "prices": [], "places_new": [], "corrections": []}
AUTH = "https://identitytoolkit.googleapis.com/v1"
DB = "https://firestore.googleapis.com/v1"


def space_id(code: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", norm_code(code).encode("utf-8"), SALT, int(iterations), 16).hex()


def fb_cfg(cfg: dict) -> dict | None:
    f = cfg.get("staff_firebase") or {}
    key, pid = str(f.get("api_key") or "").strip(), str(f.get("project_id") or "").strip()
    emu = f.get("emulator") or None              # 시험용: {auth: http://127.0.0.1:9099, db: http://127.0.0.1:8080}
    return {"key": key, "pid": pid, "emu": emu,
            "auth": f"{emu['auth']}/identitytoolkit.googleapis.com/v1" if emu else AUTH,
            "db": f"{emu['db']}/v1" if emu else DB} if key and pid else None


def meta_for_app(cfg: dict, code: str, mock: bool) -> dict | None:
    """앱에 넘길 접속 정보 (암호화된 데이터 안에만 실림)."""
    f = fb_cfg(cfg)
    if not f or mock:
        return None
    out = {"key": f["key"], "pid": f["pid"], "space": space_id(code, cfg["encryption"]["pbkdf2_iterations"])}
    if f["emu"]:
        out["emu"] = f["emu"]
    return out


def _val(v: dict):
    if "stringValue" in v:
        return v["stringValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "booleanValue" in v:
        return v["booleanValue"]
    if "timestampValue" in v:
        return v["timestampValue"]
    if "arrayValue" in v:
        return [_val(x) for x in (v["arrayValue"].get("values") or [])]
    if "mapValue" in v:
        return {k: _val(x) for k, x in (v["mapValue"].get("fields") or {}).items()}
    return None


def _docs(http: Http, url: str, tok: str) -> list[dict]:
    out, page = [], ""
    for _ in range(30):
        params = {"pageSize": 300}
        if page:
            params["pageToken"] = page
        j = http.get_json(url, "firebase", params=params, headers={"Authorization": "Bearer " + tok}, timeout=60)
        for d in j.get("documents") or []:
            row = {k: _val(v) for k, v in (d.get("fields") or {}).items()}
            row["_id"] = d["name"].rsplit("/", 1)[-1]
            out.append(row)
        page = j.get("nextPageToken") or ""
        if not page:
            break
    return out


def _kst(ts: str) -> str:
    """2026-12-18T03:00:00.123Z → 2026-12-18 12:00 (화면·요약용 한국시간)."""
    import datetime as dt
    try:
        t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")) + dt.timedelta(hours=9)
        return t.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(ts)[:16]


def fetch_staff_fb(cfg: dict, code: str, http: Http, mock: bool) -> dict | None:
    """Firestore → 구글 시트 내보내기와 같은 모양({reviews, corrections, …}). 설정이 없으면 None."""
    f = fb_cfg(cfg)
    if not f or mock:
        return None
    try:
        a = http.post_json(f"{f['auth']}/accounts:signUp?key={f['key']}", "firebase", json={"returnSecureToken": True}, timeout=30)
        tok = a["idToken"]
        base = (f"{f['db']}/projects/{f['pid']}/databases/(default)/documents/sites/"
                + space_id(code, cfg["encryption"]["pbkdf2_iterations"]))
        rv = _docs(http, base + "/reviews", tok)
        fx = _docs(http, base + "/fixes", tok)
    except Exception as e:                       # 연결 실패해도 웹 근거만으로 채점은 계속
        log.warning("직원 평가(Firebase) 읽기 실패: %s", e)
        return dict(EMPTY)
    reviews = [{"review_id": r["_id"], "created_at": _kst(r.get("updated_at")), "place_id": r.get("place_id"),
                "place_name": r.get("place_name"), "nickname": r.get("nickname"), "team": r.get("team"),
                "rating": r.get("rating"), "tags": ",".join(r.get("tags") or []), "comment": r.get("comment"),
                "visit_type": r.get("visit_type"), "spent_pp": r.get("spent_pp") or "", "menu_eaten": r.get("menu_eaten") or "",
                "wait_min": "", "status": "공개"} for r in rv if r.get("place_id") and r.get("rating")]
    fixes = [{"corr_id": r["_id"], "created_at": _kst(r.get("updated_at")), "place_id": r.get("place_id"),
              "place_name": r.get("place_name"), "type": r.get("type"), "detail": r.get("detail") or "", "status": "접수"}
             for r in fx if r.get("place_id")]
    log.info("직원 평가(Firebase): 평가 %d건 · 정정 제보 %d건", len(reviews), len(fixes))
    return {"reviews": reviews, "prices": [], "places_new": [], "corrections": fixes}
