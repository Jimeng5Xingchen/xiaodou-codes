"""邀请码"邀请名额"机制。

规则
----
- 每个站内分享码默认可被 3 名用户"邀请使用"（名额上限可在管理端调整）。
- 每名用户对同一个码只能使用一次（数据库 UNIQUE(code, user_id) 保证）。
- 名额用满后，该码被标记为"已用完"，不再出现在可领取池。
- 有人成功使用时，给分享者发放贡献分（规则 code_used）。

设计要点
--------
- 本模块只负责名额的存储与判定，不判断码的来源类型；
  调用方（app.py）负责校验"该码是站内分享码且真实存在"。
- 所有写操作共用 store._lock，避免与贡献分加分并发冲突。
"""

from __future__ import annotations

import time
from typing import Any

import db as store

DEFAULT_QUOTA = 3
MIN_QUOTA = 1
MAX_QUOTA = 50


# ---------------------------------------------------------------------------
# 名额配置
# ---------------------------------------------------------------------------

def quota() -> int:
    """每个邀请码的邀请名额上限（管理端可配置，默认 3）。"""
    raw = store.get_setting("invite_quota", str(DEFAULT_QUOTA))
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = DEFAULT_QUOTA
    return max(MIN_QUOTA, min(MAX_QUOTA, n))


def set_quota(value: Any) -> dict[str, Any]:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return {"ok": False, "error": "名额必须是数字"}
    if n < MIN_QUOTA or n > MAX_QUOTA:
        return {"ok": False, "error": f"名额需在 {MIN_QUOTA}-{MAX_QUOTA} 之间"}
    store.set_setting("invite_quota", str(n))
    return {"ok": True, "message": "邀请名额已保存", "quota": n}


# ---------------------------------------------------------------------------
# 使用判定
# ---------------------------------------------------------------------------

def used_count(code: str) -> int:
    """某个码已被多少名用户使用。"""
    code = (code or "").strip().upper()[:20]
    if not code:
        return 0
    with store.db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM code_uses WHERE code=?", (code,)
        ).fetchone()
    return int(row["c"] or 0)


def used_by_user(code: str, user_id: int) -> bool:
    """某用户是否已使用过某个码。"""
    code = (code or "").strip().upper()[:20]
    if not code or not user_id:
        return False
    with store.db() as conn:
        row = conn.execute(
            "SELECT 1 FROM code_uses WHERE code=? AND user_id=?",
            (code, int(user_id)),
        ).fetchone()
    return bool(row)


def my_used_codes(user_id: int) -> list[str]:
    """当前用户已使用过的邀请码列表。"""
    if not user_id:
        return []
    with store.db() as conn:
        rows = conn.execute(
            "SELECT code FROM code_uses WHERE user_id=? ORDER BY id DESC",
            (int(user_id),),
        ).fetchall()
    return [r["code"] for r in rows]


def stats(codes: list[str] | None = None, user_id: int = 0) -> dict[str, dict[str, Any]]:
    """批量返回每个码的名额使用情况（供列表/详情展示）。

    返回: {code: {"used":n,"quota":q,"left":n,"exhausted":bool,"usedByMe":bool}}
    """
    limit = quota()
    codes = [str(c or "").strip().upper()[:20] for c in (codes or []) if c]
    out: dict[str, dict[str, Any]] = {}
    if not codes:
        return out
    placeholders = ",".join("?" for _ in codes)
    with store.db() as conn:
        rows = conn.execute(
            f"SELECT code,COUNT(*) AS c FROM code_uses WHERE code IN ({placeholders}) "
            "GROUP BY code",
            codes,
        ).fetchall()
        counts = {r["code"]: int(r["c"] or 0) for r in rows}
        mine: set[str] = set()
        if user_id:
            mrows = conn.execute(
                f"SELECT code FROM code_uses WHERE user_id=? AND code IN ({placeholders})",
                (int(user_id), *codes),
            ).fetchall()
            mine = {r["code"] for r in mrows}
    for code in codes:
        used = counts.get(code, 0)
        out[code] = {
            "used": used,
            "quota": limit,
            "left": max(0, limit - used),
            "exhausted": used >= limit,
            "usedByMe": code in mine,
        }
    return out


def record_use(code: str, user_id: int) -> dict[str, Any]:
    """记录一次"邀请使用"。返回 ok / 剩余名额 / 是否已用完。

    注意：重复使用者返回 ok=True 但 usedByMe=True、changed=False，
    便于前端幂等处理（不重复加分）。
    名额已满返回 ok=False。
    """
    code = (code or "").strip().upper()[:20]
    if not code or not user_id:
        return {"ok": False, "error": "请先登录后再使用邀请码"}
    limit = quota()
    with store._lock, store.db() as conn:
        # 是否已用过（幂等）
        exists = conn.execute(
            "SELECT 1 FROM code_uses WHERE code=? AND user_id=?",
            (code, int(user_id)),
        ).fetchone()
        if exists:
            used = conn.execute(
                "SELECT COUNT(*) AS c FROM code_uses WHERE code=?", (code,)
            ).fetchone()
            n = int(used["c"] or 0)
            return {
                "ok": True, "changed": False, "usedByMe": True,
                "used": n, "quota": limit, "left": max(0, limit - n),
                "exhausted": n >= limit,
                "message": "你已经使用过这个邀请码了",
            }
        # 名额是否已满
        used = conn.execute(
            "SELECT COUNT(*) AS c FROM code_uses WHERE code=?", (code,)
        ).fetchone()
        n = int(used["c"] or 0)
        if n >= limit:
            return {
                "ok": False, "changed": False, "exhausted": True,
                "used": n, "quota": limit, "left": 0,
                "error": "这个邀请码的邀请名额已用完",
            }
        conn.execute(
            "INSERT INTO code_uses(code,user_id,created_at) VALUES(?,?,?)",
            (code, int(user_id), int(time.time())),
        )
        n += 1
    return {
        "ok": True, "changed": True, "usedByMe": True,
        "used": n, "quota": limit, "left": max(0, limit - n),
        "exhausted": n >= limit,
        "message": "使用成功" + ("，该码名额已用完" if n >= limit else f"，剩余 {limit - n} 个名额"),
    }
