"""第三方授权抓取：平台目录、凭证加密存取、过期治理。

安全约定
--------
- 任何返回给前端的字典都**不含** ``secret_enc`` / 明文凭证。
- 明文凭证只在 ``save_grant``（用户提交瞬间）与 ``collect_cookies``（采集注入瞬间）
  短暂出现于内存，绝不写日志、绝不进响应。
- 授权是否可用于抓取，由管理端开关 ``grant_capture_enabled`` 统一控制。
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

import auth
import db as store
import grant_crypto

# 过期天数可选项：7 / 18 / 20 / 30，默认 30（一个月）
TTL_OPTIONS = (7, 18, 20, 30)
DEFAULT_TTL_DAYS = 30

# 默认平台目录。管理员可在管理端覆盖 login_url / qr_url / enabled。
# login_url 是第三方登录页地址，前端「套一层」展示；qr_url 是可选扫码授权地址。
PLATFORM_DEFAULTS: list[dict[str, Any]] = [
    {
        "key": "weibo", "name": "微博", "icon": "微",
        "login_url": "https://passport.weibo.com/sso/signin",
        "qr_url": "https://passport.weibo.com/sso/signin",
        "hint": "登录后复制浏览器 Cookie，粘贴到下方完成授权。",
    },
    {
        "key": "zhihu", "name": "知乎", "icon": "知",
        "login_url": "https://www.zhihu.com/signin",
        "qr_url": "https://www.zhihu.com/signin",
        "hint": "知乎支持扫码登录；也可在登录后粘贴 Cookie。",
    },
    {
        "key": "tieba", "name": "贴吧", "icon": "贴",
        "login_url": "https://passport.baidu.com/v2/?login",
        "qr_url": "https://passport.baidu.com/v2/?login",
        "hint": "登录后复制 Cookie 完成授权。",
    },
    {
        "key": "wechat", "name": "微信公众号", "icon": "微",
        "login_url": "https://weixin.sogou.com/",
        "qr_url": "",
        "hint": "搜狗微信无需登录即可搜索；如需授权请粘贴 Cookie。",
    },
    {
        "key": "xiaohongshu", "name": "小红书", "icon": "书",
        "login_url": "https://www.xiaohongshu.com/login",
        "qr_url": "https://www.xiaohongshu.com/login",
        "hint": "小红书支持扫码登录；登录后粘贴 Cookie 完成授权。",
    },
    {
        "key": "douyin", "name": "抖音", "icon": "抖",
        "login_url": "https://www.douyin.com/login",
        "qr_url": "https://www.douyin.com/login",
        "hint": "支持扫码登录；登录后粘贴 Cookie 完成授权。",
    },
    {
        "key": "douban", "name": "豆瓣小组", "icon": "豆",
        "login_url": "https://accounts.douban.com/passport/login",
        "qr_url": "https://accounts.douban.com/passport/login",
        "hint": "豆瓣对匿名抓取限流严格，授权后可显著提升命中率。",
    },
    {
        "key": "bilibili", "name": "B站", "icon": "B",
        "login_url": "https://passport.bilibili.com/login",
        "qr_url": "https://passport.bilibili.com/login",
        "hint": "支持扫码登录；登录后粘贴 Cookie 完成授权。",
    },
]


# ---------------------------------------------------------------------------
# 管理配置
# ---------------------------------------------------------------------------

def capture_enabled() -> bool:
    return store.get_setting("grant_capture_enabled", "0") == "1"


def ttl_days() -> int:
    try:
        value = int(store.get_setting("grant_ttl_days", str(DEFAULT_TTL_DAYS)))
    except ValueError:
        return DEFAULT_TTL_DAYS
    return value if value in TTL_OPTIONS else DEFAULT_TTL_DAYS


def platform_overrides() -> dict[str, dict[str, Any]]:
    raw = store.get_setting_json("grant_platform_overrides", {})
    return raw if isinstance(raw, dict) else {}


def platforms() -> list[dict[str, Any]]:
    """返回合并后的平台目录（供前端展示，不含任何凭证）。"""
    overrides = platform_overrides()
    out: list[dict[str, Any]] = []
    for base in PLATFORM_DEFAULTS:
        item = dict(base)
        item.update(overrides.get(base["key"], {}) or {})
        item["enabled"] = bool(item.get("enabled", True))
        out.append({
            "key": item["key"],
            "name": item["name"],
            "icon": item["icon"],
            "loginUrl": item.get("login_url", ""),
            "qrUrl": item.get("qr_url", ""),
            "hint": item.get("hint", ""),
            "enabled": item["enabled"],
        })
    return out


def admin_view() -> dict[str, Any]:
    return {
        "captureEnabled": capture_enabled(),
        "ttlDays": ttl_days(),
        "ttlOptions": list(TTL_OPTIONS),
        "platforms": platforms(),
    }


def update_admin_config(payload: dict[str, Any]) -> dict[str, Any]:
    """保存管理端配置。"""
    if "captureEnabled" in payload:
        val = payload["captureEnabled"]
        store.set_setting("grant_capture_enabled", "1" if val in (True, 1, "1", "true") else "0")
    if "ttlDays" in payload:
        try:
            days = int(payload["ttlDays"])
        except (TypeError, ValueError):
            return {"ok": False, "error": "有效期参数不合法"}
        if days not in TTL_OPTIONS:
            return {"ok": False, "error": "有效期只能是 7 / 18 / 20 / 30 天"}
        store.set_setting("grant_ttl_days", str(days))
    if "platforms" in payload:
        raw = payload["platforms"]
        if not isinstance(raw, list):
            return {"ok": False, "error": "平台配置格式不正确"}
        overrides: dict[str, dict[str, Any]] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            if not key or not any(p["key"] == key for p in PLATFORM_DEFAULTS):
                continue
            overrides[key] = {
                "login_url": str(item.get("loginUrl") or "").strip()[:500],
                "qr_url": str(item.get("qrUrl") or "").strip()[:500],
                "hint": str(item.get("hint") or "").strip()[:200],
                "enabled": bool(item.get("enabled", True)),
            }
        store.set_setting_json("grant_platform_overrides", overrides)
    return {"ok": True, "message": "第三方授权配置已保存", "config": admin_view()}


# ---------------------------------------------------------------------------
# 用户授权
# ---------------------------------------------------------------------------

def _cleanup_expired(conn) -> None:
    """把过期授权标记为已撤销（保留记录，便于统计）。"""
    now = int(time.time())
    conn.execute(
        "UPDATE third_party_grants SET revoked_at=? "
        "WHERE revoked_at=0 AND expires_at>0 AND expires_at<?",
        (now, now),
    )


def list_grants(user_id: int) -> list[dict[str, Any]]:
    """列出用户授权（脱敏，无密文）。"""
    if not user_id:
        return []
    now = int(time.time())
    with store.db() as conn:
        _cleanup_expired(conn)
        rows = conn.execute(
            "SELECT platform, fingerprint, login_name, auth_mode, created_at, expires_at, "
            "last_used_at, use_count, revoked_at FROM third_party_grants WHERE user_id=? "
            "ORDER BY id DESC",
            (int(user_id),),
        ).fetchall()
    out = []
    for r in rows:
        revoked = bool(r["revoked_at"])
        expired = bool(r["expires_at"] and r["expires_at"] <= now)
        out.append({
            "platform": r["platform"],
            "fingerprint": r["fingerprint"] or "",
            "loginName": r["login_name"] or "",
            "authMode": r["auth_mode"] or "cookie",
            "createdAt": int(r["created_at"] or 0),
            "expiresAt": int(r["expires_at"] or 0),
            "daysLeft": max(0, (int(r["expires_at"] or 0) - now) // 86400),
            "lastUsedAt": int(r["last_used_at"] or 0),
            "useCount": int(r["use_count"] or 0),
            "revoked": revoked,
            "expired": expired,
            "active": (not revoked and not expired),
        })
    return out


def save_grant(
    user_id: int,
    platform: str,
    secret: str,
    login_name: str = "",
    auth_mode: str = "cookie",
) -> dict[str, Any]:
    """保存授权凭证（加密入库）。"""
    if not user_id:
        return {"ok": False, "error": "请先登录"}
    platform = (platform or "").strip().lower()
    valid_keys = {p["key"] for p in PLATFORM_DEFAULTS}
    if platform not in valid_keys:
        return {"ok": False, "error": "不支持的平台"}
    secret = (secret or "").strip()
    if len(secret) < 8:
        return {"ok": False, "error": "凭证内容太短，请粘贴完整的 Cookie 或 Token"}
    if len(secret) > 8000:
        return {"ok": False, "error": "凭证内容过长"}

    enc = grant_crypto.encrypt(secret)
    fp = grant_crypto.fingerprint(secret)
    now = int(time.time())
    expires = now + ttl_days() * 86400
    with store._lock, store.db() as conn:
        _cleanup_expired(conn)
        conn.execute(
            "INSERT INTO third_party_grants("
            "user_id,platform,secret_enc,fingerprint,login_name,auth_mode,"
            "created_at,expires_at,last_used_at,use_count,revoked_at) "
            "VALUES(?,?,?,?,?,?,?,?,0,0,0) "
            "ON CONFLICT(user_id,platform) DO UPDATE SET "
            "secret_enc=excluded.secret_enc, fingerprint=excluded.fingerprint, "
            "login_name=excluded.login_name, auth_mode=excluded.auth_mode, "
            "created_at=excluded.created_at, expires_at=excluded.expires_at, "
            "last_used_at=0, use_count=0, revoked_at=0",
            (int(user_id), platform, enc, fp,
             (login_name or "").strip()[:60], (auth_mode or "cookie")[:20], now, expires),
        )
    return {
        "ok": True,
        "message": "授权已加密保存",
        "grant": next((g for g in list_grants(int(user_id)) if g["platform"] == platform), None),
    }


def revoke_grant(user_id: int, platform: str) -> dict[str, Any]:
    with store._lock, store.db() as conn:
        conn.execute(
            "UPDATE third_party_grants SET revoked_at=?, secret_enc='', fingerprint='' "
            "WHERE user_id=? AND platform=? AND revoked_at=0",
            (int(time.time()), int(user_id), (platform or "").strip().lower()),
        )
    return {"ok": True, "message": "授权已撤销，凭证已清除"}


def revoke_grant_by_id(grant_id: int) -> dict[str, Any]:
    """管理员按记录 ID 强制撤销授权。"""
    with store._lock, store.db() as conn:
        cur = conn.execute(
            "UPDATE third_party_grants SET revoked_at=?, secret_enc='', fingerprint='' "
            "WHERE id=? AND revoked_at=0",
            (int(time.time()), int(grant_id)),
        )
    if cur.rowcount:
        return {"ok": True, "message": "授权已强制撤销，凭证已清除"}
    return {"ok": False, "error": "授权不存在或已撤销"}


def revoke_all_for_user(user_id: int) -> None:
    """注销账号时调用：清除该用户全部凭证。"""
    with store._lock, store.db() as conn:
        conn.execute(
            "UPDATE third_party_grants SET revoked_at=?, secret_enc='', fingerprint='' "
            "WHERE user_id=? AND revoked_at=0",
            (int(time.time()), int(user_id)),
        )


# ---------------------------------------------------------------------------
# 采集器接入
# ---------------------------------------------------------------------------

def collect_cookies() -> dict[str, str]:
    """返回当前可用于抓取的凭证字典 ``{platform: 明文}``。

    仅在管理开关打开时才解密。返回值的明文只存在于调用方内存中。
    """
    if not capture_enabled():
        return {}
    now = int(time.time())
    with store.db() as conn:
        rows = conn.execute(
            "SELECT platform, secret_enc FROM third_party_grants "
            "WHERE revoked_at=0 AND expires_at>? AND secret_enc!=''",
            (now,),
        ).fetchall()
    out: dict[str, str] = {}
    for r in rows:
        plain = grant_crypto.decrypt(r["secret_enc"] or "")
        if plain:
            out[r["platform"]] = plain
    if out:
        try:
            with store._lock, store.db() as conn:
                conn.execute(
                    "UPDATE third_party_grants SET last_used_at=?, use_count=use_count+1 "
                    "WHERE revoked_at=0 AND expires_at>? AND secret_enc!=''",
                    (now, now),
                )
        except sqlite3.Error:
            pass
    return out


def admin_grant_stats() -> dict[str, Any]:
    """管理端统计（全部脱敏，不含凭证）。"""
    now = int(time.time())
    with store.db() as conn:
        rows = conn.execute(
            "SELECT g.id, g.platform, g.user_id, u.email, g.fingerprint, g.created_at, g.expires_at, "
            "g.last_used_at, g.use_count, g.revoked_at FROM third_party_grants g "
            "LEFT JOIN users u ON u.id=g.user_id ORDER BY g.id DESC LIMIT 100"
        ).fetchall()
    items = []
    for r in rows:
        revoked = bool(r["revoked_at"])
        expired = bool(r["expires_at"] and r["expires_at"] <= now)
        email = r["email"] or ""
        if "@" in email:
            email = email[0] + "***@" + email.split("@", 1)[1]
        items.append({
            "id": int(r["id"]),
            "platform": r["platform"],
            "user": email,
            "fingerprint": r["fingerprint"] or "",
            "createdAt": int(r["created_at"] or 0),
            "expiresAt": int(r["expires_at"] or 0),
            "lastUsedAt": int(r["last_used_at"] or 0),
            "useCount": int(r["use_count"] or 0),
            "active": not revoked and not expired,
            "status": "已撤销" if revoked else ("已过期" if expired else "生效中"),
        })
    active = sum(1 for i in items if i["active"])
    return {"items": items, "activeCount": active, "total": len(items)}
