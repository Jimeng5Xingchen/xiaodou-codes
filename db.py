"""SQLite 存储层：连接、建表、系统设置读写。

用户表在原有基础上扩展了管理员与治理字段：
- role       角色：user / admin
- status     账号状态：active / banned
- group_id   所属用户组（0 表示未分组）
- ban_reason 封禁原因

新增表：
- groups          用户组（可自定义分类）
- settings        键值型系统设置（邮箱白名单、特殊符号开关、初始化标记等）
- mail_accounts   系统授权发件邮箱（多账号，可指定默认发件人）

MCP 授权相关：
- mcp_tokens      AI 客户端连接令牌（只存 SHA-256 摘要，可过期 / 可撤销）
- mcp_clients     已注册的 MCP 客户端（记录授权来源与回调地址）
- mcp_auth_codes  浏览器远端授权的一次性授权码（OAuth 2.1 风格 + PKCE）

第三方授权抓取相关：
- third_party_grants  用户对各社区的授权凭证（只存密文 + 脱敏指纹）

社区治理相关：
- announcements  站内公告（管理员发布，首页/全局展示）
- notices        系统通知（可发给全体或指定用户）
- notice_reads   通知已读回执（按用户记录）
- links          友链（内置 + 管理员自定义，支持分组）
- contribution_logs  贡献分流水（发布 / 分享标注等行为）
- code_uses     邀请码邀请名额使用记录（每码可被 N 名用户使用，每人每码限一次）
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "users.sqlite3")

_lock = threading.RLock()


@contextmanager
def db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """建表 + 兼容旧库补列。幂等，可重复调用。"""
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                username TEXT DEFAULT '',
                bio TEXT DEFAULT '',
                gender TEXT DEFAULT '',
                password_hash TEXT DEFAULT '',
                password_salt TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                last_login INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS codes(
                email TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                sent_at INTEGER NOT NULL,
                attempts INTEGER DEFAULT 0,
                purpose TEXT DEFAULT 'login'
            );
            CREATE TABLE IF NOT EXISTS sessions(
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submissions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                source TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                UNIQUE(code, user_id)
            );
            CREATE TABLE IF NOT EXISTS groups(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS mail_accounts(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT UNIQUE NOT NULL,
                provider TEXT DEFAULT 'smtp',
                host TEXT DEFAULT '',
                port INTEGER DEFAULT 465,
                use_ssl INTEGER DEFAULT 1,
                password TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                is_default INTEGER DEFAULT 0,
                note TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mcp_tokens(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT DEFAULT '',
                token_hash TEXT UNIQUE NOT NULL,
                token_prefix TEXT DEFAULT '',
                scopes TEXT DEFAULT '',
                client_id TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                last_used_at INTEGER DEFAULT 0,
                revoked_at INTEGER DEFAULT 0,
                use_count INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mcp_clients(
                client_id TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                redirect_uris TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                approved_at INTEGER DEFAULT 0,
                approved_by INTEGER DEFAULT 0,
                last_used_at INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mcp_auth_codes(
                code TEXT PRIMARY KEY,
                client_id TEXT DEFAULT '',
                user_id INTEGER NOT NULL,
                redirect_uri TEXT DEFAULT '',
                scope TEXT DEFAULT '',
                state TEXT DEFAULT '',
                code_challenge TEXT DEFAULT '',
                code_challenge_method TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                used_at INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS third_party_grants(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                secret_enc TEXT DEFAULT '',
                fingerprint TEXT DEFAULT '',
                login_name TEXT DEFAULT '',
                auth_mode TEXT DEFAULT 'cookie',
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                last_used_at INTEGER DEFAULT 0,
                use_count INTEGER DEFAULT 0,
                revoked_at INTEGER DEFAULT 0,
                UNIQUE(user_id, platform)
            );
            CREATE TABLE IF NOT EXISTS announcements(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT DEFAULT '',
                content TEXT DEFAULT '',
                link TEXT DEFAULT '',
                level TEXT DEFAULT 'info',
                enabled INTEGER DEFAULT 1,
                pinned INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notices(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT DEFAULT '',
                content TEXT DEFAULT '',
                audience TEXT DEFAULT 'all',
                target_user_id INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notice_reads(
                notice_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                read_at INTEGER NOT NULL,
                PRIMARY KEY(notice_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS links(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                description TEXT DEFAULT '',
                icon TEXT DEFAULT '',
                group_name TEXT DEFAULT '友情链接',
                sort_order INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                builtin INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                UNIQUE(name, url)
            );
            CREATE TABLE IF NOT EXISTS contribution_logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                points INTEGER NOT NULL,
                note TEXT DEFAULT '',
                related_code TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS code_uses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(code, user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_mcp_tokens_user ON mcp_tokens(user_id);
            CREATE INDEX IF NOT EXISTS idx_mcp_codes_user ON mcp_auth_codes(user_id);
            CREATE INDEX IF NOT EXISTS idx_grants_user ON third_party_grants(user_id);
            CREATE INDEX IF NOT EXISTS idx_grants_expiry ON third_party_grants(expires_at);
            CREATE INDEX IF NOT EXISTS idx_notices_created ON notices(created_at);
            CREATE INDEX IF NOT EXISTS idx_contrib_user ON contribution_logs(user_id);
            CREATE INDEX IF NOT EXISTS idx_links_group ON links(group_name, sort_order);
            CREATE INDEX IF NOT EXISTS idx_code_uses_code ON code_uses(code);
            CREATE INDEX IF NOT EXISTS idx_code_uses_user ON code_uses(user_id);
            """
        )
        # 兼容旧库：补齐后加的资料列 / 治理列
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        for col, ddl in (
            ("username", "TEXT DEFAULT ''"),
            ("bio", "TEXT DEFAULT ''"),
            ("gender", "TEXT DEFAULT ''"),
            ("password_hash", "TEXT DEFAULT ''"),
            ("password_salt", "TEXT DEFAULT ''"),
            ("role", "TEXT DEFAULT 'user'"),
            ("status", "TEXT DEFAULT 'active'"),
            ("group_id", "INTEGER DEFAULT 0"),
            ("ban_reason", "TEXT DEFAULT ''"),
            ("banned_at", "INTEGER DEFAULT 0"),
            ("contribution", "INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
        code_cols = {row["name"] for row in conn.execute("PRAGMA table_info(codes)")}
        if "purpose" not in code_cols:
            conn.execute("ALTER TABLE codes ADD COLUMN purpose TEXT DEFAULT 'login'")
        # submissions 增加发布者描述（站内码可编辑，其他人可查看）
        sub_cols = {row["name"] for row in conn.execute("PRAGMA table_info(submissions)")}
        if "description" not in sub_cols:
            conn.execute("ALTER TABLE submissions ADD COLUMN description TEXT DEFAULT ''")
        # 索引必须在补列之后创建（旧库新增列才有 group_id）
        conn.execute("CREATE INDEX IF NOT EXISTS idx_users_group ON users(group_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_contrib_rank ON users(contribution DESC)")


# ---------- 系统设置（键值） ----------

def get_setting(key: str, default: str = "") -> str:
    try:
        with db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default
    except sqlite3.Error:
        return default


def set_setting(key: str, value: str) -> None:
    with _lock, db() as conn:
        set_setting_conn(conn, key, value)


def set_setting_conn(conn, key: str, value: str) -> None:
    """在已有连接上写设置（避免嵌套开连接导致 SQLite 锁等待）。"""
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def get_setting_json(key: str, default: Any = None) -> Any:
    raw = get_setting(key, "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def set_setting_json(key: str, value: Any) -> None:
    set_setting(key, json.dumps(value, ensure_ascii=False))


def all_settings() -> dict[str, str]:
    try:
        with db() as conn:
            rows = conn.execute("SELECT key,value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}
    except sqlite3.Error:
        return {}
