"""[수집] 공공데이터 식당 목록 → 대상 선정 → Tavily 본문 발췌 → data/raw/collected.json

  python scripts/collect_apis.py            # 실제 수집 (GitHub Secrets 필요)
  python scripts/collect_apis.py --mock     # 가상 데이터로 전 과정 시험 (키 불필요)

식당 목록·위치·영업상태: 공공데이터포털 '행정안전부_식품_일반음식점 조회서비스' (저장·가공 가능)
후기·가격 근거: Tavily Search (본문은 메모리·임시 폴더에서만 사용)
data/raw/ 는 실행 서버 임시 폴더. 저장소에 올리지 않고 워크플로 종료 시 삭제.
"""
from __future__ import annotations

import argparse
import time
import csv
import os
import re
import statistics
import urllib.parse

import yaml

import mock_data
from common import (place_query, CONFIG, RAW, Http, estimate_drive_min, haversine_m, load_config, log, month_str, now_kst,
                    passcode, setup_logging, walk_min_to_home, write_json, zone_for)
from sources import curated as cur
from sources.evidence import core_name
from sources.public_data import PublicRestaurants
from sources.staff_firebase import fetch_staff_fb
from sources.staff_sheet import fetch_staff
from sources.tavily import Tavily
from state import load_state


def load_overrides() -> dict:
    p = CONFIG / "overrides.yml"
    o = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    o = o or {}
    return {"exclude_ids": set(map(str, o.get("exclude_ids") or [])),
            "include_ids": set(map(str, o.get("include_ids") or [])),
            "exclude_names": [str(x) for x in (o.get("exclude_names") or [])],
            "fixed": {str(k): v for k, v in (o.get("fixed") or {}).items()}}


def load_seed_menu() -> dict[str, list[dict]]:
    p = CONFIG / "seed_menu.csv"
    out: dict[str, list[dict]] = {}
    if not p.exists():
        return out
    with p.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                name = core_name(row["place_name"])
                price = int(str(row["price"]).replace(",", "").strip())
            except (KeyError, ValueError):
                continue
            if not name or price <= 0:
                continue
            out.setdefault(name, []).append({
                "name": row.get("menu_name", "").strip(), "price": price, "unit": row.get("unit", "1인").strip() or "1인",
                "serves": int(row.get("serves") or 1), "kind": (row.get("kind") or "main").strip(),
                "updated": (row.get("updated") or month_str()).strip(), "src": "seed", "conf": 0.8})
    return out


def dong_of(addr: str) -> str:
    m = re.search(r"\(([가-힣0-9]+동)[,)]", addr or "")          # 도로명주소 괄호 안 법정동
    if m:
        return m.group(1)
    for tok in str(addr or "").split():
        if re.fullmatch(r"[가-힣0-9]+(동|읍|면)", tok):
            return tok
    return ""


def map_link(name: str, addr: str) -> str:
    """카카오맵 가게 검색 바로가기 링크 (API 아님 — 링크만 제공)."""
    return "https://map.kakao.com/link/search/" + urllib.parse.quote(place_query(name))


def normalize(s: dict, anchor: tuple[float, float], cfg: dict) -> dict | None:
    if any(k in s["cat_raw"] + " " + s["name"] for k in cfg["selection"]["exclude_category_keywords"]):
        return None
    dist = round(haversine_m(anchor[0], anchor[1], s["lat"], s["lng"]))
    if dist > cfg["search_radius_m"]:
        return None
    drive = estimate_drive_min(dist, cfg)
    zone = zone_for(drive, cfg["zones"])
    if zone is None:
        return None
    addr = s["road"] or s["lot"]
    return {
        "id": f"p:{s['pid']}", "src_id": s["pid"], "name": s["name"],
        "category": {"main": s["cat_main"], "sub": s["cat_raw"], "full": f"{s['cat_main']} > {s['cat_raw']}"},
        "address": addr, "dong": dong_of(s["road"]) or dong_of(s["lot"]), "geo": {"lat": s["lat"], "lng": s["lng"]},
        "phone": s.get("phone"), "permit": s.get("permit") or None, "links": {"kakao": map_link(s["name"], s["road"] or s["lot"])},
        "access": {"dist_m": int(dist), "drive_min": drive, "drive_src": "est", "zone": zone,
                   "home_walk_min": walk_min_to_home(s["lat"], s["lng"], cfg)},
    }


def from_curated(c: dict, anchor: tuple[float, float], cfg: dict) -> dict | None:
    """조사 식당 → 수집 형식 (공공데이터 목록에 없을 때도 노출)."""
    p = normalize({"pid": c["id"].split(":", 1)[1], "name": c["name"], "cat_raw": c["category"].get("sub") or "",
                   "cat_main": c["category"].get("main") or "기타", "road": c["address"], "lot": "",
                   "lat": c["geo"]["lat"], "lng": c["geo"]["lng"], "phone": None}, anchor, cfg)
    if p:
        p["id"] = c["id"]
        p["dong"] = p["dong"] or next((t for t in c["address"].split() if t.endswith("동")), "")
        if (c.get("geo") or {}).get("src") in ("dong", "osm-road", "addr-near"):
            p["geo"]["approx"] = True      # 동 중심점·도로 위 대략 위치 → 화면에 '위치 대략' 표시
    return p


def attach_curated(p: dict, c: dict) -> None:
    p["curated"] = {"id": c["id"], "checked": c.get("checked"), "summary": c.get("summary", "")}
    p["curated_web"] = cur.evidence(c)
    p["curated_assessment"] = cur.assessment(c, p["curated_web"])
    p["curated_menu"] = cur.menu(c)


def resolve_anchor(cfg: dict, rows: list[dict]) -> tuple[float, float]:
    a = cfg["anchor"]
    if a.get("lat") and a.get("lng"):
        return float(a["lat"]), float(a["lng"])
    dong = (a.get("dong") or "").strip()
    pts = [(r["lat"], r["lng"]) for r in rows if dong and dong in (r["lot"] + r["road"])]
    if len(pts) >= 3:
        log.warning("기준점 좌표가 없어 '%s' 식당 %d곳의 중앙 위치를 기준점으로 씁니다. 정확한 좌표를 넣어 주세요.", dong, len(pts))
        return statistics.median(p[0] for p in pts), statistics.median(p[1] for p in pts)
    raise SystemExit("기준점이 없습니다. SITE_PRIVATE_YML 에 anchor.lat / anchor.lng (또는 anchor.dong)을 넣어 주세요.")


def mention_count(corpus_compact: str, name: str) -> int:
    n = core_name(name)
    if len(n) < 3 and not re.search(r"[A-Za-z]", n):   # 두 글자 상호는 오탐이 많아 제외
        return 0
    return corpus_compact.count(n)


def select(places: dict[str, dict], prev_ids: set[str], ov: dict, cfg: dict) -> tuple[list[str], list[str]]:
    """(이번 달 반드시 다시 보는 식당, 새로 발굴할 후보 — 우선순위순)
    한 번 채점한 식당은 계속 유지하고, 매달 새 후보를 정해진 수만큼 추가해 목록을 늘려 간다."""
    ids = [pid for pid in places
           if places[pid]["src_id"] not in ov["exclude_ids"]
           and not any(x and x in places[pid]["name"] for x in ov["exclude_names"])]
    chosen = [pid for pid in ids if places[pid]["src_id"] in ov["include_ids"]]
    chosen += [pid for pid in ids if pid in prev_ids and pid not in chosen]
    fresh = [p for p in ids if p not in chosen and places[p]["access"]["zone"] in (1, 2, 3)]
    # 웹에서 이름이 자주 보인 집(발굴 검색) → 가까운 권역 → 가까운 거리 순
    fresh.sort(key=lambda p: (0 if places[p]["mentions"] > 0 else 1, -places[p]["mentions"],
                              places[p]["access"]["zone"], places[p]["access"]["dist_m"]))
    return chosen, fresh


def web_search_on(cfg: dict) -> bool:
    """Tavily 없이 Claude 웹 검색 도구로 근거를 직접 찾는 방식인지."""
    llm = cfg.get("llm") or {}
    return llm.get("enabled", True) is not False and bool((llm.get("web_search") or {}).get("enabled"))


def web_search_tool(cfg: dict) -> dict:
    from screen_with_llm import ws_tool
    return ws_tool(cfg["llm"])


def preflight_llm(cfg: dict, http: Http) -> None:
    """Claude API에 짧은 요청 1건을 보내 키·모델·요청 형식을 확인. 실패하면 Tavily를 쓰기 전에 중단한다."""
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key or cfg["llm"].get("enabled", True) is False:
        return
    from screen_with_llm import API, Claude
    c = Claude(key, http, cfg, "연결 점검입니다. 검색하지 말고 도구도 쓰지 말고 '확인'이라고만 답하세요.")
    body = c.params("연결 점검")
    if web_search_on(cfg):                   # 웹 검색 도구가 조직 설정에서 꺼져 있으면 여기서 400으로 걸러짐 (검색은 하지 않음)
        body["tools"] = [web_search_tool(cfg)] + body["tools"]
    body["max_tokens"] = 300
    try:
        http.post_json(f"{API}/messages", "anthropic", headers=c.h, json=body, timeout=120)
        log.info("Claude API 사전 점검 통과 (%s)", cfg["llm"]["model"])
    except Exception as e:
        raise SystemExit(f"Claude API 사전 점검 실패 — 후기 검색 크레딧을 쓰기 전에 중단합니다: {str(e)[:300]}")


def export_candidates(places: dict, chosen: list, fresh: list, n_new: int, keep, month: str) -> None:
    """직접 조사(수작업 채점)용 후보 목록. 공공 인허가 정보만 담고, 후기·원문은 없음."""
    def row(pid: str, kind: str, rank: int) -> dict:
        p = places[pid]
        return {"rank": rank, "kind": kind, "id": pid, "src_id": p["src_id"], "name": p["name"],
                "reg_name": p.get("reg_name") or "", "category": p["category"]["full"], "address": p["address"],
                "dong": p["dong"], "lat": p["geo"]["lat"], "lng": p["geo"]["lng"], "phone": p.get("phone"),
                "permit": p.get("permit"), "dist_m": p["access"]["dist_m"], "zone": p["access"]["zone"],
                "drive_min": p["access"]["drive_min"]}
    batch = set(fresh[:n_new])
    existing = [c for c in chosen if c not in batch and ("curated" not in places[c] or not keep(places[c]))]
    rows = [row(c, "curated" if "curated" in places[c] else "existing", i) for i, c in enumerate(existing, 1)]
    rows += [row(c, "new" if i <= n_new else "reserve", i) for i, c in enumerate(fresh, 1)]
    write_json(RAW / "candidates.json", {"generated_at": now_kst().isoformat(timespec="seconds"), "month": month,
                                         "counts": {"existing": len(existing), "curated": sum(1 for c in existing if "curated" in places[c]), "new": min(n_new, len(fresh)),
                                                    "reserve": max(0, len(fresh) - n_new)},
                                         "rows": rows})
    log.info("후보 목록 저장 → data/raw/candidates.json (기존 미채점 %d · 이번 발굴 %d · 예비 %d) — Tavily·AI 호출 없음",
             len(existing), min(n_new, len(fresh)), max(0, len(fresh) - n_new))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="가상 데이터로 실행 (API 호출 없음)")
    ap.add_argument("--curated", action="store_true", help="직접 조사 데이터(config/curated.yml)만으로 실행 (API 없음)")
    ap.add_argument("--public-only", action="store_true", help="공공데이터 키만 있을 때: 조사 식당을 인허가 데이터와 짝지어 좌표만 바로잡음 (Tavily·AI 없음)")
    ap.add_argument("--export-candidates", action="store_true",
                    help="공공데이터 수집·중복 제외·후보 선정까지만 하고 후보 목록을 data/raw/candidates.json 으로 저장 (Tavily·AI 호출 없음, 저장소 변경 없음)")
    ap.add_argument("--limit", type=int, default=0, help="대상 식당 수 제한 (시험용)")
    ap.add_argument("--month", default="", help=argparse.SUPPRESS)
    args = ap.parse_args()
    setup_logging()
    if args.export_candidates:
        args.public_only = True                    # 검색·AI 없이 공공데이터와 조사 자료만 사용

    cfg = load_config(args.mock)
    code = passcode()
    http = Http()
    month = args.month or month_str()
    state = load_state(code, args.mock)
    prev_ids = set((state.get("snapshot") or {}).keys())
    ov = load_overrides()
    if not args.mock:          # AI 조사에서 유령·배달 전용·폐업·흔적 없음으로 판정된 곳은 목록에서 뺀다
        try:
            from sources import research_ledger
            neg = research_ledger.negatives(research_ledger.load())
            if neg:
                ov["exclude_ids"] |= neg
                log.info("AI 조사 판정으로 제외: %d곳 (배달 전용·폐업·흔적 없음 등)", len(neg))
        except Exception as e:
            log.warning("AI 조사 장부 읽기 건너뜀: %s", e)
    seeds = load_seed_menu()
    locality = list(cfg["selection"]["locality_tokens"])

    # ── 1. 식당 목록 (공공데이터) · 기준점 ──────────────────
    curated = [] if args.mock else cur.load()
    public_ok = False
    if args.mock:
        anchor = (cfg["anchor"]["lat"], cfg["anchor"]["lng"])
        rows = mock_data.places(*anchor)
    elif args.curated:
        if not (cfg["anchor"].get("lat") and cfg["anchor"].get("lng")):
            raise SystemExit("--curated 실행에는 SITE_PRIVATE_YML 의 anchor.lat / anchor.lng 가 필요합니다.")
        anchor = (float(cfg["anchor"]["lat"]), float(cfg["anchor"]["lng"]))
        rows = []
    else:
        rows, public_ok = [], False
        for attempt in (1, 2):
            try:
                rows = PublicRestaurants(os.environ.get("DATA_GO_KR_KEY", ""), http, cfg).all()
                public_ok = True
                break
            except RuntimeError as e:                      # 공공데이터포털 접속 장애(시간 초과 등)
                log.warning("공공데이터 접속 실패(%d/2): %s", attempt, str(e)[:200])
                if attempt == 1:
                    time.sleep(60)
        if not public_ok:
            cache = state.get("public_cache") or {}
            rows = cache.get("rows") or []
            log.warning("공공데이터포털 접속이 안 되어 %s 인허가 목록(%d곳)으로 진행합니다. 새 식당 발굴은 %s",
                        f"{cache.get('month')} 저장분" if rows else "저장된", len(rows),
                        "저장분 기준으로 합니다." if rows else "다음 실행으로 미룹니다(직접 조사·기존 식당 평가는 진행).")
        if args.export_candidates and not rows:
            raise SystemExit("공공데이터를 받지 못해 후보 목록을 만들 수 없습니다. 잠시 뒤 다시 실행하세요.")
        anchor = resolve_anchor(cfg, rows)

    places, near_rows = {}, []
    for r in rows:
        p = normalize(r, anchor, cfg)
        if p:
            places[p["id"]] = p
            near_rows.append(r)                    # 반경 안 인허가 행 — 공공데이터 장애 대비 저장용
    # 직접 조사 식당: 공공데이터와 짝지으면 id 를 조사 id 로 고정, 못 찾으면 조사 좌표로 추가
    by_cid = {c["id"]: c for c in curated}
    pairs = cur.match(places, curated) if curated and places else {}
    for pid, cid in pairs.items():
        p = places.pop(pid)
        p["id"] = cid
        p["reg_name"] = p["name"]                 # 인허가 상호(검색 보조용)
        p["name"] = by_cid[cid]["name"]           # 화면·맛 근거 표는 조사 이름 기준
        places[cid] = p
    for c in curated:
        if c["id"] not in places:
            p = from_curated(c, anchor, cfg)
            if p:
                places[c["id"]] = p
    for cid in by_cid:
        if cid in places:
            attach_curated(places[cid], by_cid[cid])
    if curated:
        log.info("직접 조사 식당 %d곳 반영 (공공데이터와 짝 %d · 조사 좌표 사용 %d)",
                 sum(1 for c in by_cid if c in places), len(pairs), sum(1 for c in by_cid if c in places) - len(pairs))
    log.info("권역 내 영업 중 식당: %d곳 (Zone1 %d · Zone2 %d · Zone3 %d)", len(places),
             *[sum(1 for p in places.values() if p["access"]["zone"] == z) for z in (1, 2, 3)])

    # ── 2. 인기도 (Tavily 탐색 검색) · 대상 선정 ──────────────
    tav = None if args.mock or args.curated or args.public_only or not cfg["sources"]["tavily"] else Tavily(os.environ.get("TAVILY_API_KEY", ""), http, cfg)
    use_ws = not (args.mock or args.curated or args.public_only) and tav is None and web_search_on(cfg)
    if use_ws:
        log.info("근거 수집 방식: Claude 웹 검색 (Tavily 미사용, 식당당 검색 최대 %s회)",
                 (cfg["llm"].get("web_search") or {}).get("max_uses", 3))
    if tav or use_ws:
        preflight_llm(cfg, http)                 # 유료 검색을 쓰기 전에 AI 호출이 되는지 먼저 확인
    if args.mock:
        for p in places.values():
            p["mentions"] = mock_data.mentions(p["src_id"])
    elif args.curated or args.public_only:
        for p in places.values():
            p["mentions"] = 0
    else:
        corpus = tav.discover(cfg["selection"]["discovery_queries"]) if tav else ""
        compact = re.sub(r"\s+", "", corpus)
        for p in places.values():
            p["mentions"] = mention_count(compact, p["name"])
        del corpus, compact                                        # 본문 즉시 폐기
    near = []
    if args.public_only:
        cur_names = {core_name(c["name"]) for c in curated} | {core_name(p.get("reg_name") or "") for p in places.values() if "curated" in p}
        # 키가 공공데이터뿐이어도 현장 반경(license_all_within_m) 안은 인허가 목록 전체를 싣는다 → 근거가 없으니 '미개척 로컬'(별점 없음)로 표시
        lim_m = int(cfg["selection"].get("license_all_within_m") or 0)
        near = sorted([pid for pid in places if "curated" not in places[pid]
                       and (places[pid]["access"]["dist_m"] <= lim_m if lim_m else places[pid]["access"]["zone"] == 1)
                       and places[pid]["src_id"] not in ov["exclude_ids"]
                       and not any(x and x in places[pid]["name"] for x in ov["exclude_names"])
                       and core_name(places[pid]["name"]) not in cur_names],
                      key=lambda pid: places[pid]["access"]["dist_m"])[: int(cfg["selection"].get("license_all_max") or cfg["selection"]["max_zone1"])]
        log.info("현장 인근 인허가 식당 %d곳 추가 (미개척 로컬로 표시)", len(near))
    # 직접 조사로 이미 별점 근거(광고 제외 N건)가 있고 조사한 지 keep 개월이 안 지난 집은 다시 검색·AI 채점하지 않음
    keep_m = int(cfg["selection"].get("curated_keep_months") or 0)
    need_ev = int(cfg["weights"]["min_evidence_for_grade"])
    def keep_curated(p: dict) -> bool:
        if not keep_m or "curated" not in p:
            return False
        if len([w for w in p.get("curated_web") or [] if not w.get("ad")]) < need_ev:
            return False
        m_ = re.match(r"(\d{4})[-.](\d{1,2})", str(p["curated"].get("checked") or ""))
        n_ = re.match(r"(\d{4})[-.](\d{1,2})", str(month))
        if not (m_ and n_):
            return False
        age = (int(n_[1]) * 12 + int(n_[2])) - (int(m_[1]) * 12 + int(m_[2]))
        return age < keep_m

    fresh: list[str] = []
    if args.curated:
        chosen = list(places)
    elif args.public_only and not args.export_candidates:
        chosen = [c for c in places if "curated" in places[c]] + near
    else:
        chosen, fresh = select(places, prev_ids, ov, cfg)
        # 이미 평가한 집은 새 후보에서 제외 — 직접 조사 식당과 상호가 같은 인허가 행(주소가 달라 짝을 못 지은 경우 포함)도 중복으로 보고 뺀다
        done_names = {core_name(c["name"]) for c in curated} | {core_name(places[c]["name"]) for c in chosen} \
            | {core_name(places[c].get("reg_name") or "") for c in chosen}
        done_names.discard("")
        before = len(fresh)
        fresh = [c for c in fresh if core_name(places[c]["name"]) not in done_names]
        if before - len(fresh):
            log.info("이미 평가된 식당과 이름이 같은 후보 %d곳 제외", before - len(fresh))
    chosen = [c for c in places if "curated" in places[c] and c not in chosen] + chosen   # 조사 식당은 항상 포함
    n_new = 0
    seeded = bool(state.get("discovery_seeded"))
    if fresh:
        # 새 후보 수 = 설정값과 Tavily 남은 예산(식당당 평균 2크레딧 가정) 중 작은 쪽 → 기존 식당 근거가 예산 부족으로 끊기지 않게
        budget = int(cfg["tavily"]["monthly_credit_budget"]) - len(cfg["selection"].get("discovery_queries") or [])
        existing = len([c for c in chosen if args.mock or not keep_curated(places[c])])
        first_ai = not state.get("discovery_seeded")          # 첫 대규모 발굴을 아직 안 함 = 첫 실행
        want = int(cfg["selection"].get("new_first_run" if first_ai else "new_per_month") or cfg["selection"].get("new_per_month") or 0)
        new_limit = int(os.environ.get("NEW_LIMIT") or 0)     # 시험 실행: 새 식당 몇 곳만
        if new_limit:
            want = min(want, new_limit)
            log.info("시험 실행: 새 식당 %d곳까지만", new_limit)
        if use_ws or args.export_candidates:
            n_new = min(len(fresh), max(0, want))              # Tavily 예산과 무관 (Claude 웹 검색 또는 목록 내보내기)
        else:
            n_new = min(len(fresh), max(0, min(want, (budget - 2 * existing) // 2)))
        # 무료 갱신(검색 없음)·시험 실행은 첫 발굴로 치지 않음
        seeded = seeded or (first_ai and n_new > 0 and public_ok and (tav is not None or use_ws) and not new_limit)
        chosen += fresh[:n_new]
        log.info("새로 발굴해 채점할 후보 %d곳 (%s 목표 %d곳, 후보 %d곳 중, 이번 달 검색 예산 기준)",
                 n_new, "첫 실행" if first_ai else "월간", want, len(fresh))
    if args.limit:
        chosen = chosen[: args.limit]
    log.info("채점 대상: %d곳 (전월 유지 %d)", len(chosen), len([c for c in chosen if c in prev_ids]))
    if args.export_candidates:
        export_candidates(places, chosen, fresh, n_new, keep_curated, month)
        return

    # ── 3. 대상별 근거 수집 ─────────────────────────────────
    kept = 0
    out = []
    for n, pid in enumerate(chosen, 1):
        p = places[pid]
        tokens = locality + ([p["dong"]] if p["dong"] else [])
        if not args.mock and keep_curated(p):
            p["web"] = []                                        # 조사 평가를 그대로 사용 (Tavily·AI 생략)
            kept += 1
        elif use_ws:
            p["web"] = []
            p["search"] = True                                   # 채점 단계에서 Claude가 웹 검색으로 근거를 직접 찾음
        else:
            p["web"] = mock_data.evidence(p["src_id"], month) if args.mock else (tav.evidence(p["name"], tokens) if tav else [])
        p.setdefault("mentions", 0)
        p["popularity"] = {"mentions": p.pop("mentions", 0)}
        p["license"] = "영업"                                     # 공공데이터 영업 중 목록에서 왔으므로
        p["seed_menu"] = (p.pop("curated_menu", None) or []) + seeds.get(core_name(p["name"]), [])
        p["fixed"] = ov["fixed"].get(p["src_id"], {})
        p["first_seen"] = (state.get("snapshot") or {}).get(pid, {}).get("first_seen") or month
        out.append(p)
        if n % 25 == 0:
            log.info("  근거 수집 %d/%d", n, len(chosen))
    if kept:
        log.info("직접 조사 평가 유지 %d곳 (검색·AI 채점 생략, 조사 후 %d개월 지나면 다시 채점)", kept, keep_m)

    # 직원 평가: Firebase 설정이 있으면 Firebase, 없으면 구글 시트(Apps Script) — 둘 다 없으면 빈 값
    staff = fetch_staff_fb(cfg, os.environ.get("SITE_PASSCODE", ""), http, args.mock) if os.environ.get("SITE_PASSCODE") else None
    if staff is None:
        staff = fetch_staff(os.environ.get("GAS_URL", ""), os.environ.get("GAS_EXPORT_TOKEN", ""), http,
                            bool(cfg["sources"].get("staff_sheet")) and not args.mock)

    write_json(RAW / "collected.json", {
        "generated_at": now_kst().isoformat(timespec="seconds"), "month": month, "mock": args.mock,
        "mode": "mock" if args.mock else ("curated" if args.curated else "public" if args.public_only else "real"),
        "anchor": {"label": cfg["anchor"]["label"], "lat": anchor[0], "lng": anchor[1]},
        "places": out, "staff": staff,
        "public_cache": {"month": month, "rows": near_rows} if public_ok else None,   # 다음 달 장애 대비
        "discovery_seeded": seeded,
        "stats": {"calls": http.calls, "tavily_credits": tav.credits if tav else 0, "candidates": len(places),
                  "web_search_places": sum(1 for x in out if x.get("search"))},
    })
    log.info("수집 완료 → data/raw/collected.json  (API 호출: %s, Tavily 크레딧 %s)", http.calls, tav.credits if tav else 0)


if __name__ == "__main__":
    main()
