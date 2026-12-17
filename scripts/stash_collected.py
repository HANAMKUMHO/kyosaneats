"""수집 결과(data/raw/collected.json)를 현장 코드로 암호화해 보관하거나 되돌린다.

pack   : collected.json → collected.enc.json  (Actions 아티팩트로 3일 보관 — AI 단계만 다시 돌릴 때 사용)
unpack : collected.enc.json → collected.json   (이전 실행의 수집 결과로 AI 채점만 다시)
pack-candidates   : candidates.json → candidates.enc.json (후보 목록 내보내기, 직접 조사용)
unpack-candidates : candidates.enc.json → candidates.json

후기 원문 발췌가 들어 있으므로 평문은 저장소·아티팩트에 남기지 않는다.
"""
from __future__ import annotations

import sys

from common import RAW, load_config, log, passcode, read_json, setup_logging, write_json
from crypto_util import decrypt_json, encrypt_json

PLAIN = RAW / "collected.json"
ENC = RAW / "collected.enc.json"
CAND = RAW / "candidates.json"
CAND_ENC = RAW / "candidates.enc.json"


def main() -> None:
    setup_logging()
    cmd = (sys.argv[1:] or [""])[0]
    code = passcode()
    if cmd == "pack":
        col = read_json(PLAIN)
        if not col:
            log.warning("보관할 수집 결과가 없습니다.")
            return
        it = load_config(False)["encryption"]["pbkdf2_iterations"]
        write_json(ENC, encrypt_json(col, code, it), compact=True)
        log.info("수집 결과 암호화 보관 → %s (%d곳)", ENC.name, len(col.get("places") or []))
    elif cmd == "unpack":
        env = read_json(ENC)
        if not env:
            raise SystemExit("이전 실행의 수집 결과(collected.enc.json)를 찾지 못했습니다. Run ID를 확인하거나 3일이 지났는지 확인하세요.")
        col = decrypt_json(env, code)
        write_json(PLAIN, col)
        log.info("이전 수집 결과 복원 (%s, %d곳) — 후기 검색 없이 AI 채점만 진행", col.get("generated_at"), len(col.get("places") or []))
    elif cmd == "pack-candidates":
        cand = read_json(CAND)
        if not cand:
            raise SystemExit("후보 목록(candidates.json)이 없습니다.")
        it = load_config(False)["encryption"]["pbkdf2_iterations"]
        write_json(CAND_ENC, encrypt_json(cand, code, it), compact=True)
        log.info("후보 목록 암호화 → %s (%d곳)", CAND_ENC.name, len(cand.get("rows") or []))
    elif cmd == "unpack-candidates":
        env = read_json(CAND_ENC)
        if not env:
            raise SystemExit("candidates.enc.json 을 찾지 못했습니다.")
        write_json(CAND, decrypt_json(env, code))
        log.info("후보 목록 복원 → %s", CAND.name)
    else:
        raise SystemExit("사용법: python scripts/stash_collected.py pack|unpack|pack-candidates|unpack-candidates")


if __name__ == "__main__":
    main()
