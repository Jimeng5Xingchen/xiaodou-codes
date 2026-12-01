"""社区治理：公告 / 系统通知 / 友链 / 贡献分。

设计要点
--------
- **公告**：管理员发布，首页顶部与全局可见，可置顶、可带链接。
- **系统通知**：发给全体或指定用户，用户端有未读角标，可标记已读。
- **友链**：内置默认友链（可编辑 / 删除），管理员可增删，按分组展示。
- **贡献分**：发布站内邀请码、分享标注等行为加分；默认规则可在管理端自定义。
"""

from __future__ import annotations

import time
from typing import Any

import auth
import db as store

# ---------------------------------------------------------------------------
# 贡献分规则
# ---------------------------------------------------------------------------

# 默认规则：key -> (名称, 分值, 说明)
DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "site_publish": {"name": "发布站内邀请码", "points": 5, "desc": "通过官方校验并收录到站内分享"},
    "external_share": {"name": "站外分享", "points": 2, "desc": "分享带原文的站外邀请码"},
    "share_mark": {"name": "分享标注", "points": 1, "desc": "为邀请码补充描述 / 来源标注"},
    "code_verified": {"name": "有效码被采纳", "points": 1, "desc": "发布的码经官方校验有效"},
    "code_used": {"name": "邀请码被使用", "points": 2, "desc": "你分享的码被其他用户成功使用一次"},
}


def contribution_rules() -> dict[str, dict[str, Any]]:
    """读取规则（覆盖默认值，允许管理员改分值 / 新增自定义规则）。"""
    custom = store.get_setting_json("contribution_rules", {})
    rules = {k: dict(v) for k, v in DEFAULT_RULES.items()}
    if isinstance(custom, dict):
        for k, v in custom.items():
            if not isinstance(v, dict):
                continue
            try:
                points = int(v.get("points", 0))
            except (TypeError, ValueError):
                points = 0
            #  negative points 允许（用于扣分），但限制范围
            points = max(-100, min(1000, points))
            rules[k] = {
                "name": str(v.get("name") or rules.get(k, {}).get("name") or k)[:40],
                "points": points,
                "desc": str(v.get("desc") or rules.get(k, {}).get("desc") or "")[:100],
            }
    return rules


def update_contribution_rules(payload: dict[str, Any]) -> dict[str, Any]:
    """保存管理员自定义的贡献分规则。"""
    raw = payload.get("rules") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {"ok": False, "error": "规则格式不正确"}
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or len(key) > 40 or not isinstance(v, dict):
            continue
        try:
            points = int(v.get("points", 0))
        except (TypeError, ValueError):
            points = 0
        clean[key] = {
            "name": str(v.get("name") or key).strip()[:40] or key,
            "points": max(-100, min(1000, points)),
            "desc": str(v.get("desc") or "").strip()[:100],
        }
    store.set_setting_json("contribution_rules", clean)
    return {"ok": True, "message": "贡献分规则已保存", "rules": contribution_rules()}


def award(user_id: int, action: str, note: str = "", related_code: str = "") -> int:
    """按规则给用户加分，返回本次加分值。"""
    if not user_id:
        return 0
    rule = contribution_rules().get(action)
    if not rule:
        return 0
    points = int(rule.get("points", 0))
    if points == 0:
        return 0
    with store._lock, store.db() as conn:
        conn.execute(
            "UPDATE users SET contribution=COALESCE(contribution,0)+? WHERE id=?",
            (points, int(user_id)),
        )
        conn.execute(
            "INSERT INTO contribution_logs(user_id,action,points,note,related_code,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (int(user_id), action, points, note[:200], related_code[:20], int(time.time())),
        )
    return points


def contribution_view(user_id: int, limit: int = 50) -> dict[str, Any]:
    """用户贡献分总览：当前分、排行、流水。"""
    total = 0
    rank = 0
    with store.db() as conn:
        row = conn.execute(
            "SELECT contribution FROM users WHERE id=?", (int(user_id),)
        ).fetchone()
        if row:
            total = int(row["contribution"] or 0)
        # 排名：贡献分高于我的人数 + 1
        r = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE COALESCE(contribution,0)>? "
            "AND status!='deleted'",
            (total,),
        ).fetchone()
        rank = int(r["c"] or 0) + 1
        logs = conn.execute(
            "SELECT action,points,note,related_code,created_at FROM contribution_logs "
            "WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (int(user_id), max(1, min(int(limit), 200))),
        ).fetchall()
    return {
        "total": total,
        "rank": rank,
        "logs": [
            {
                "action": l["action"],
                "points": int(l["points"] or 0),
                "note": l["note"] or "",
                "relatedCode": l["related_code"] or "",
                "createdAt": int(l["created_at"] or 0),
            }
            for l in logs
        ],
        "rules": contribution_rules(),
    }


def leaderboard(limit: int = 20) -> list[dict[str, Any]]:
    """贡献榜（脱敏邮箱），附带每位用户分享码被使用的次数。"""
    with store.db() as conn:
        rows = conn.execute(
            "SELECT id,email,username,contribution FROM users "
            "WHERE status!='deleted' AND COALESCE(contribution,0)>0 "
            "ORDER BY contribution DESC,id ASC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        # 一次性聚合：每个分享者被使用的次数
        used_map: dict[int, int] = {}
        try:
            used_rows = conn.execute(
                "SELECT s.user_id AS uid, COUNT(*) AS c FROM code_uses cu "
                "JOIN submissions s ON s.code=cu.code "
                "GROUP BY s.user_id"
            ).fetchall()
            used_map = {int(r["uid"]): int(r["c"] or 0) for r in used_rows}
        except Exception:
            pass
    out = []
    for i, r in enumerate(rows):
        email = r["email"] or ""
        masked = (email[0] + "***@" + email.split("@", 1)[1]) if "@" in email else ""
        out.append({
            "rank": i + 1,
            "name": r["username"] or (email.split("@")[0] if email else "用户"),
            "emailMasked": masked,
            "contribution": int(r["contribution"] or 0),
            "invited": used_map.get(int(r["id"]), 0),
        })
    return out


# ---------------------------------------------------------------------------
# 公告
# ---------------------------------------------------------------------------

def list_announcements(public_only: bool = False) -> list[dict[str, Any]]:
    with store.db() as conn:
        if public_only:
            rows = conn.execute(
                "SELECT * FROM announcements WHERE enabled=1 "
                "ORDER BY pinned DESC,id DESC LIMIT 50"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM announcements ORDER BY pinned DESC,id DESC LIMIT 100"
            ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "title": r["title"] or "",
            "content": r["content"] or "",
            "link": r["link"] or "",
            "level": r["level"] or "info",
            "enabled": bool(r["enabled"]),
            "pinned": bool(r["pinned"]),
            "createdAt": int(r["created_at"] or 0),
            "updatedAt": int(r["updated_at"] or 0),
        }
        for r in rows
    ]


def save_announcement(payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "").strip()[:100]
    content = str(payload.get("content") or "").strip()[:2000]
    if not title and not content:
        return {"ok": False, "error": "标题和内容不能都为空"}
    now = int(time.time())
    item_id = int(payload.get("id") or 0)
    with store._lock, store.db() as conn:
        values = (
            title,
            content,
            str(payload.get("link") or "").strip()[:500],
            str(payload.get("level") or "info")[:20],
            1 if payload.get("enabled", True) else 0,
            1 if payload.get("pinned", False) else 0,
        )
        if item_id:
            conn.execute(
                "UPDATE announcements SET title=?,content=?,link=?,level=?,enabled=?,pinned=?,"
                "updated_at=? WHERE id=?",
                (*values, now, item_id),
            )
        else:
            conn.execute(
                "INSERT INTO announcements(title,content,link,level,enabled,pinned,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (*values, now, now),
            )
    return {"ok": True, "message": "公告已保存", "announcements": list_announcements()}


def delete_announcement(item_id: int) -> dict[str, Any]:
    with store._lock, store.db() as conn:
        conn.execute("DELETE FROM announcements WHERE id=?", (int(item_id),))
    return {"ok": True, "message": "公告已删除", "announcements": list_announcements()}


# ---------------------------------------------------------------------------
# 系统通知
# ---------------------------------------------------------------------------

def list_notices(user_id: int = 0, admin: bool = False) -> list[dict[str, Any]]:
    now = int(time.time())
    with store.db() as conn:
        rows = conn.execute(
            "SELECT * FROM notices ORDER BY id DESC LIMIT 200"
        ).fetchall()
        out = []
        for r in rows:
            audience = r["audience"] or "all"
            visible = admin
            if not visible and user_id:
                if audience == "all":
                    visible = True
                elif audience == "user" and int(r["target_user_id"] or 0) == int(user_id):
                    visible = True
            if not visible:
                continue
            read = False
            if user_id:
                rr = conn.execute(
                    "SELECT 1 FROM notice_reads WHERE notice_id=? AND user_id=?",
                    (r["id"], int(user_id)),
                ).fetchone()
                read = bool(rr)
            out.append({
                "id": int(r["id"]),
                "title": r["title"] or "",
                "content": r["content"] or "",
                "audience": audience,
                "targetUserId": int(r["target_user_id"] or 0),
                "createdAt": int(r["created_at"] or 0),
                "read": read,
                "fresh": (now - int(r["created_at"] or 0)) < 7 * 86400,
            })
    return out


def unread_count(user_id: int) -> int:
    if not user_id:
        return 0
    return sum(1 for n in list_notices(user_id) if not n["read"])


def save_notice(payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "").strip()[:100]
    content = str(payload.get("content") or "").strip()[:2000]
    if not title and not content:
        return {"ok": False, "error": "标题和内容不能都为空"}
    audience = str(payload.get("audience") or "all")
    if audience not in ("all", "user"):
        audience = "all"
    try:
        target = int(payload.get("targetUserId") or 0)
    except (TypeError, ValueError):
        target = 0
    if audience == "user" and not target:
        return {"ok": False, "error": "请指定接收用户 ID"}
    with store._lock, store.db() as conn:
        conn.execute(
            "INSERT INTO notices(title,content,audience,target_user_id,created_at) "
            "VALUES(?,?,?,?,?)",
            (title, content, audience, target, int(time.time())),
        )
    return {"ok": True, "message": "系统通知已发布", "notices": list_notices(admin=True)}


def delete_notice(item_id: int) -> dict[str, Any]:
    with store._lock, store.db() as conn:
        conn.execute("DELETE FROM notices WHERE id=?", (int(item_id),))
        conn.execute("DELETE FROM notice_reads WHERE notice_id=?", (int(item_id),))
    return {"ok": True, "message": "通知已删除", "notices": list_notices(admin=True)}


def mark_notice_read(user_id: int, notice_id: int = 0) -> dict[str, Any]:
    if not user_id:
        return {"ok": False, "error": "请先登录"}
    now = int(time.time())
    with store._lock, store.db() as conn:
        if notice_id:
            conn.execute(
                "INSERT OR IGNORE INTO notice_reads(notice_id,user_id,read_at) VALUES(?,?,?)",
                (int(notice_id), int(user_id), now),
            )
        else:
            for n in list_notices(user_id):
                conn.execute(
                    "INSERT OR IGNORE INTO notice_reads(notice_id,user_id,read_at) VALUES(?,?,?)",
                    (int(n["id"]), int(user_id), now),
                )
    return {"ok": True, "unread": unread_count(user_id)}


# ---------------------------------------------------------------------------
# 友链
# ---------------------------------------------------------------------------

BUILTIN_LINKS: list[dict[str, str]] = [
    {
        "name": "小豆 AI 接力站", "url": "https://xiaodou.ybqs.cloud/",
        "description": "公益邀请码接力共享社区，三步完成接力", "icon": "豆",
        "group_name": "小豆社区",
    },
    {
        "name": "本站 GitHub 仓库", "url": "https://github.com/Jimeng5Xingchen/xiaodou-codes",
        "description": "源码开源地址，欢迎 Star 与反馈", "icon": "GH",
        "group_name": "小豆社区",
    },
]


def seed_builtin_links() -> None:
    """首次启动时写入内置友链（已存在的不重复插入，被删除的内置链不再复活）。"""
    with store._lock, store.db() as conn:
        seeded = store.get_setting("links_seeded", "") == "1"
        if seeded:
            return
        for i, item in enumerate(BUILTIN_LINKS):
            conn.execute(
                "INSERT OR IGNORE INTO links(name,url,description,icon,group_name,sort_order,"
                "enabled,builtin,created_at) VALUES(?,?,?,?,?,?,1,1,?)",
                (item["name"], item["url"], item["description"], item["icon"],
                 item["group_name"], i, int(time.time())),
            )
        store.set_setting_conn(conn, "links_seeded", "1")


def list_links(public_only: bool = False) -> list[dict[str, Any]]:
    with store.db() as conn:
        if public_only:
            rows = conn.execute(
                "SELECT * FROM links WHERE enabled=1 ORDER BY group_name,sort_order,id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM links ORDER BY group_name,sort_order,id"
            ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "name": r["name"] or "",
            "url": r["url"] or "",
            "description": r["description"] or "",
            "icon": r["icon"] or "",
            "groupName": r["group_name"] or "友情链接",
            "sortOrder": int(r["sort_order"] or 0),
            "enabled": bool(r["enabled"]),
            "builtin": bool(r["builtin"]),
        }
        for r in rows
    ]


def grouped_links() -> list[dict[str, Any]]:
    """按分组聚合友链（前端社交找码页展示）。"""
    groups: dict[str, list] = {}
    for link in list_links(public_only=True):
        groups.setdefault(link["groupName"], []).append(link)
    return [
        {"name": name, "links": items}
        for name, items in sorted(groups.items(), key=lambda x: (-len(x[1]), x[0]))
    ]


def save_link(payload: dict[str, Any]) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()[:60]
    url = str(payload.get("url") or "").strip()[:500]
    if not name or not url:
        return {"ok": False, "error": "名称和网址不能为空"}
    if not (url.startswith("http://") or url.startswith("https://")):
        return {"ok": False, "error": "网址需以 http:// 或 https:// 开头"}
    try:
        sort = int(payload.get("sortOrder") or 0)
    except (TypeError, ValueError):
        sort = 0
    now = int(time.time())
    item_id = int(payload.get("id") or 0)
    with store._lock, store.db() as conn:
        values = (
            name, url,
            str(payload.get("description") or "").strip()[:300],
            str(payload.get("icon") or "").strip()[:10],
            str(payload.get("groupName") or "友情链接").strip()[:40] or "友情链接",
            sort,
            1 if payload.get("enabled", True) else 0,
        )
        if item_id:
            conn.execute(
                "UPDATE links SET name=?,url=?,description=?,icon=?,group_name=?,sort_order=?,"
                "enabled=? WHERE id=?",
                (*values, item_id),
            )
        else:
            conn.execute(
                "INSERT INTO links(name,url,description,icon,group_name,sort_order,enabled,"
                "builtin,created_at) VALUES(?,?,?,?,?,?,?,0,?)",
                (*values, now),
            )
    return {"ok": True, "message": "友链已保存", "links": list_links()}


def delete_link(item_id: int) -> dict[str, Any]:
    with store._lock, store.db() as conn:
        conn.execute("DELETE FROM links WHERE id=?", (int(item_id),))
    return {"ok": True, "message": "友链已删除", "links": list_links()}


# ---------------------------------------------------------------------------
# 站内码描述（发布者编辑 / 他人查看）
# ---------------------------------------------------------------------------

def set_description(user_id: int, code: str, description: str) -> dict[str, Any]:
    """发布者编辑自己分享的码描述。"""
    code = (code or "").strip().upper()[:20]
    description = (description or "").strip()[:300]
    if not code:
        return {"ok": False, "error": "邀请码不能为空"}
    with store._lock, store.db() as conn:
        row = conn.execute(
            "SELECT id FROM submissions WHERE code=? AND user_id=?",
            (code, int(user_id)),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "只能编辑自己分享的邀请码"}
        conn.execute(
            "UPDATE submissions SET description=? WHERE code=? AND user_id=?",
            (description, code, int(user_id)),
        )
    # 同步到内存快照，让前端立即可见
    try:
        import app as _app
        with _app._lock:
            info = _app._submitted.get(code)
            if info and int(info.get("user_id") or 0) == int(user_id):
                info["description"] = description
        _app._save_submitted()
    except Exception:
        pass
    if description:
        award(user_id, "share_mark", f"描述：{description[:40]}", code)
    return {"ok": True, "message": "描述已保存", "description": description}


def descriptions_for(user_id: int = 0) -> dict[str, str]:
    """取所有码描述（或某用户的），供聚合展示。"""
    with store.db() as conn:
        if user_id:
            rows = conn.execute(
                "SELECT code,description FROM submissions WHERE user_id=? AND description!=''",
                (int(user_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT code,description FROM submissions WHERE description!=''"
            ).fetchall()
    return {r["code"]: r["description"] for r in rows}
