"""현장 코드 기반 암호화 — 브라우저 WebCrypto(AES-GCM + PBKDF2-SHA256)와 호환.

봉투 형식:
  {"v":1, "alg":"AES-GCM", "kdf":"PBKDF2-SHA256", "iter":300000,
   "salt":<b64 16B>, "iv":<b64 12B>, "aad":"kyosan-eats/v1", "ct":<b64 암호문+인증태그>}

브라우저 복호화 요지:
  key = PBKDF2(normCode(입력), salt, iter, SHA-256) → AES-GCM 256
  crypto.subtle.decrypt({name:'AES-GCM', iv, additionalData: utf8(aad)}, key, ct)
  코드가 틀리면 인증 실패(예외) → "코드가 맞지 않습니다"
"""
from __future__ import annotations

import base64
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from common import norm_code

AAD = "kyosan-eats/v1"


def _key(code: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(norm_code(code).encode("utf-8"))


def encrypt_json(obj, code: str, iterations: int = 300000) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(_key(code, salt, iterations)).encrypt(iv, plain, AAD.encode("utf-8"))
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return {"v": 1, "alg": "AES-GCM", "kdf": "PBKDF2-SHA256", "iter": iterations,
            "salt": b64(salt), "iv": b64(iv), "aad": AAD, "ct": b64(ct)}


def decrypt_json(env: dict, code: str):
    d = lambda s: base64.b64decode(s)
    key = _key(code, d(env["salt"]), int(env["iter"]))
    plain = AESGCM(key).decrypt(d(env["iv"]), d(env["ct"]), env.get("aad", AAD).encode("utf-8"))
    return json.loads(plain.decode("utf-8"))
