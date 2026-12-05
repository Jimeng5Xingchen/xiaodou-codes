"""抓取配置：各数据源的搜索关键词、广告过滤与内容识别开关。

配置保存在 settings 表的 ``crawl_config`` 键里（JSON）。管理页可读写，
采集器每轮刷新前由 app.refresh() 注入，无需重启服务即可生效。

结构（当前以 B 站源为主，预留其它源扩展位）：
{
  "bilibili": {
    "enabled": true,
    "keywords": ["小豆测评", "小豆邀请码", "小豆 AI", ...],
    "filterAds": true,
    "adKeywords": [...],
    "scanTitle": true,
    "scanDesc": true,
    "scanComments": true,
    "maxVideos": 60,
    "commentWorkers": 10
  }
}
"""

from __future__ import annotations

import copy
from typing import Any

import db as store

KEY = "crawl_config"

DEFAULT_CONFIG: dict[str, Any] = {
    "bilibili": {
        "enabled": True,
        "keywords": [
            "小豆邀请码",
            "小豆测评",
            "小豆 AI",
            "小豆 邀请码 分享",
            "豆包小豆 邀请码",
            "小豆 体验",
        ],
        "filterAds": True,
        "adKeywords": [
            "广告", "推广", "赞助", "恰饭", "商单", "广子",
            "下单", "购买", "优惠券", "返现", "返利", "领券",
            "淘口令", "拼多多", "淘宝", "京东", "加微信", "扫码加",
            "代刷", "刷单", "进群领", "点击链接", "福利领取",
        ],
        "scanTitle": True,
        "scanDesc": True,
        "scanComments": True,
        "maxVideos": 60,
        "commentWorkers": 10,
    },
    "reddit": {
        "enabled": True,
        "keywords": [
            "xiaodou invite code", "doubao xiaodou invite",
            "小豆邀请码", "doubao invite code", "xiaodou doubao AI",
        ],
        "filterAds": True,
        "adKeywords": [],
        "scanPosts": True,
        "scanComments": True,
        "maxPosts": 25,
    },
    "quora": {
        "enabled": True,
        "keywords": [
            "xiaodou invite code", "doubao xiaodou invite code",
            "小豆邀请码", "doubao invite code quora",
        ],
        "filterAds": True,
        "adKeywords": [],
        "maxPosts": 25,
    },
}

_MAX_KEYWORDS = 30
_MAX_AD_WORDS = 60
_MAX_TEXT = 60


def _deep_merge(default: dict, user: Any) -> dict:
    """用用户值覆盖默认值；列表整体替换（空列表表示用户主动清空）。"""
    out = copy.deepcopy(default)
    if not isinstance(user, dict):
        return out
    for key, val in user.items():
        if key not in out:
            # 未知键（预留的其它源）原样保留，便于未来扩展
            out[key] = val
            continue
        if isinstance(out[key], dict) and isinstance(val, dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def _clean_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()[:_MAX_TEXT]
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value in (1, "1", "true", "True", "on", "yes"):
        return True
    if value in (0, "0", "false", "False", "off", "no"):
        return False
    return default


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def normalize(payload: Any) -> dict[str, Any]:
    """校验并归一化用户提交的配置。"""
    cfg = _deep_merge(DEFAULT_CONFIG, payload)
    for source, defaults in DEFAULT_CONFIG.items():
        node = cfg.get(source)
        if not isinstance(node, dict):
            node = {}
        node["enabled"] = _as_bool(node.get("enabled"), bool(defaults["enabled"]))
        node["keywords"] = _clean_list(node.get("keywords"), _MAX_KEYWORDS)
        node["adKeywords"] = _clean_list(node.get("adKeywords"), _MAX_AD_WORDS)
        for flag in ("filterAds", "scanTitle", "scanDesc", "scanComments",
                     "scanPosts", "scanComments"):
            if flag in defaults:
                node[flag] = _as_bool(node.get(flag), bool(defaults[flag]))
        if "maxVideos" in defaults:
            node["maxVideos"] = _as_int(
                node.get("maxVideos"), int(defaults["maxVideos"]), 10, 200
            )
        if "commentWorkers" in defaults:
            node["commentWorkers"] = _as_int(
                node.get("commentWorkers"), int(defaults["commentWorkers"]), 1, 32
            )
        if "maxPosts" in defaults:
            node["maxPosts"] = _as_int(
                node.get("maxPosts"), int(defaults["maxPosts"]), 5, 100
            )
        cfg[source] = node
    return cfg


def get_config() -> dict[str, Any]:
    """读取配置（含默认值兜底）。DB 不可用时安全返回默认配置。"""
    try:
        raw = store.get_setting_json(KEY, None)
    except Exception:  # noqa: BLE001
        raw = None
    return normalize(raw)


def save_config(payload: Any) -> dict[str, Any]:
    """保存配置并返回给前端的最终视图。"""
    cfg = normalize(payload)
    store.set_setting_json(KEY, cfg)
    return {"ok": True, "message": "抓取配置已保存", "config": cfg}
