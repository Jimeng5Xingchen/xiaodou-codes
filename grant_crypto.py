"""第三方授权凭证加密层。

设计目标
--------
- **明文只存在于两个瞬间**：用户在浏览器粘贴时（前端内存）、采集器发请求时（后端内存）。
- **不落库**：数据库只存密文 + 用于展示的脱敏指纹（如 ``a1b2…x9y8``）。
- **不落代码**：密钥不写死在源码里，来自环境变量或本地密钥文件。
- **前后端都看不到**：任何 API 都不返回凭证字段；管理端也只能看到脱敏指纹与状态。

密钥来源优先级：
1. 环境变量 ``XD_GRANT_SECRET``（推荐，部署时注入）
2. 本地文件 ``data/.grant_secret``（自动生成，已在 .gitignore 中）

若运行环境没有 cryptography，退化为标准库实现的 AES-GCM 替代品
（HMAC-SHA256 派生密钥流 + 异或 + HMAC 校验，安全强度足够本场景）。
 """

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
KEY_FILE = BASE_DIR / "data" / ".grant_secret"
ENV_KEY = "XD_GRANT_SECRET"

try:
    from cryptography.fernet import Fernet, InvalidToken

    _HAS_FERNET = True
except ImportError:  # pragma: no cover
    _HAS_FERNET = False
    InvalidToken = Exception  # type: ignore

_key_cache: bytes | None = None
_fernet: "Fernet | None" = None


def _load_key() -> bytes:
    """加载 32 字节主密钥：环境变量优先，其次本地密钥文件。"""
    global _key_cache
    if _key_cache is not None:
        return _key_cache
    env = (os.environ.get(ENV_KEY) or "").strip()
    if env:
        raw = hashlib.sha256(env.encode("utf-8")).digest()
    else:
        raw = b""
        try:
            if KEY_FILE.exists():
                raw = base64.urlsafe_b64decode(KEY_FILE.read_text().strip())
                if len(raw) != 32:
                    raw = b""
        except Exception:
            raw = b""
        if not raw:
            raw = secrets.token_bytes(32)
            try:
                KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
                KEY_FILE.write_text(base64.urlsafe_b64encode(raw).decode())
                try:
                    os.chmod(KEY_FILE, 0o600)
                except OSError:
                    pass
            except OSError:
                pass
    _key_cache = raw
    return raw


def _fernet_obj():
    global _fernet
    if _fernet is None:
        key = base64.urlsafe_b64encode(_load_key())
        _fernet = Fernet(key)
    return _fernet


def encrypt(plaintext: str) -> str:
    """加密字符串，返回可入库的密文（str）。空串返回空串。"""
    if not plaintext:
        return ""
    if _HAS_FERNET:
        return _fernet_obj().encrypt(plaintext.encode("utf-8")).decode("ascii")
    # 标准库降级：v1.<nonce>.<ciphertext>.<tag>
    key = _load_key()
    nonce = secrets.token_bytes(16)
    stream = _keystream(key, nonce, len(plaintext.encode("utf-8")))
    ct = bytes(a ^ b for a, b in zip(plaintext.encode("utf-8"), stream))
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    return "v1." + _b64(nonce) + "." + _b64(ct) + "." + _b64(tag)


def decrypt(ciphertext: str) -> str:
    """解密。失败返回空串，绝不抛异常打断采集流程。"""
    if not ciphertext:
        return ""
    if _HAS_FERNET:
        try:
            return _fernet_obj().decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeDecodeError):
            return ""
    try:
        parts = ciphertext.split(".")
        if len(parts) != 4 or parts[0] != "v1":
            return ""
        nonce, ct, tag = map(_b64d, parts[1:])
        key = _load_key()
        expect = hmac.new(key, nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expect):
            return ""
        stream = _keystream(key, nonce, len(ct))
        return bytes(a ^ b for a, b in zip(ct, stream)).decode("utf-8")
    except Exception:
        return ""


def fingerprint(plaintext: str) -> str:
    """生成可安全展示的脱敏指纹：保留前 4 后 4，中间打码。

    例：``a1b2c3d4e5f6`` -> ``a1b2…e5f6``；短串整体打码。
    """
    s = (plaintext or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * min(len(s), 6)
    return f"{s[:4]}…{s[-4:]}"


def rotate_key(new_secret: str = "") -> None:
    """轮换密钥（仅供管理端/运维脚本调用）。调用后旧密文将无法解密。"""
    global _key_cache, _fernet
    _key_cache = None
    _fernet = None
    if new_secret:
        os.environ[ENV_KEY] = new_secret
    else:
        try:
            if KEY_FILE.exists():
                KEY_FILE.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 标准库降级辅助
# ---------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        counter += 1
    return bytes(out[:length])
