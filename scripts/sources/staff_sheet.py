"""직원 리뷰 백엔드(Apps Script) 연결 자리 — 기본 꺼짐.

나중에 추가할 때
1. gas/SETUP.md 대로 시트·웹앱 배포
2. GitHub Secret  GAS_URL ·  GAS_EXPORT_TOKEN  등록
3. config/site.yml  sources.staff_sheet: true
꺼져 있으면 빈 데이터를 돌려주고, 채점은 웹 근거만으로 진행된다.
"""
from __future__ import annotations

import json

from common import Http, log

EMPTY = {"reviews": [], "prices": [], "places_new": [], "corrections": []}


def fetch_staff(url: str, token: str, http: Http, enabled: bool) -> dict:
    if not (enabled and url and token):
        log.info("직원 리뷰 백엔드: 비활성")
        return dict(EMPTY)
    try:
        r = http.get_json(url, "staff_sheet", params={"action": "export", "token": token}, timeout=60)
        if not r.get("ok"):
            log.warning("직원 리뷰 내보내기 실패: %s", r.get("error"))
            return dict(EMPTY)
        data = r.get("data") or {}
        return {k: data.get(k) or [] for k in EMPTY}
    except Exception as e:
        log.warning("직원 리뷰 백엔드 연결 실패: %s", e)
        return dict(EMPTY)


def mark_applied(url: str, token: str, http: Http, updates: list[dict]) -> None:
    if not (url and token and updates):
        return
    try:
        http.post_json(url, "staff_sheet", data=json.dumps(
            {"action": "admin_mark", "token": token, "updates": updates}),
            headers={"Content-Type": "text/plain;charset=utf-8"})
    except Exception as e:
        log.warning("시트 반영 표시 실패: %s", e)
