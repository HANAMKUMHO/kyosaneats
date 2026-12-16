"""월간 상태(전월 스냅샷·점수 이력·LLM 캐시) — 암호화해 저장소에 보관."""
from __future__ import annotations

import copy

from common import DATA, log, read_json, write_json
from crypto_util import decrypt_json, encrypt_json

STATE = DATA / "state.enc.json"
EMPTY = {"snapshot": {}, "prev_snapshot": {}, "history": {}, "llm_cache": {}, "month": None}


def _empty(mock: bool) -> dict:
    return {**copy.deepcopy(EMPTY), "mock": mock}


def load_state(code: str, mock: bool = False) -> dict:
    env = read_json(STATE)
    if not env:
        return _empty(mock)
    try:
        s = decrypt_json(env, code)
        if bool(s.get("mock")) != bool(mock):
            log.info("이전 상태가 %s 실행 결과라 비교 기준에서 제외합니다.", "모의" if s.get("mock") else "실제")
            return _empty(mock)
        return {**_empty(mock), **s}
    except Exception:
        log.warning("이전 상태를 복호화하지 못했습니다(현장 코드 변경?). 첫 실행처럼 진행합니다.")
        return _empty(mock)


def save_state(state: dict, code: str, iterations: int) -> None:
    write_json(STATE, encrypt_json(state, code, iterations), compact=True)
