"""小豆邀请码采集器：多源抓取 + 官方接口校验 + 合并去重。

数据来源
--------
1. B 站搜索页（公开搜索结果，标题/简介中携带邀请码）
2. B 站视频评论区（UP 主与观众在评论区互贴邀请码）
3. 社区共享 JSON 快照（多个上游抓码站公开发布的数据文件）
4. 社区公开搜索页（微博/知乎/贴吧/微信公众号/小红书/抖音，官方接口前置校验）
5. 豆瓣小组（讨论搜索 + 话题详情页评论区，官方接口前置校验）
6. 豆包官方邀请页校验接口（判断邀请码是否真实存在及过期时间）

所有来源均为公开可访问内容，本工具只做聚合与状态标注。
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from typing import Any, Iterable

CST = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 邀请码形如 6 位大写字母数字，或官方分享链接里的 M-XXXXXX 形式
CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{6})(?![A-Z0-9])")
OFFICIAL_CODE_RE = re.compile(r"(?<![A-Z0-9])(M-[A-Z0-9]{6})(?![A-Z0-9])")

# 明显不是小豆邀请码的噪音词，避免误采
NOISE = {
    "ABC123", "123ABC", "OPENAI", "STATUS", "NUMBER", "INSULT", "E2SR4Z",
    "ANDROID", "IOSMAC", "SPOTIFY", "YOUTUBE", "TENCENT", "BILIBILI",
    "DOUBLE", "SECOND", "LONDON", "BEIJING", "SHANGHAI", "CHINA12",
    "PLAYER", "MASTER", "SPRING", "WINTER", "SUMMER", "AUTUMN",
    "MONDAY", "FRIDAY", "SUNDAY", "COFFEE", "MUSIC", "MOVIE",
}

# 命中邀请码上下文的关键词，用于判定来源相关度
RELEVANT_HINTS = (
    "小豆", "豆包", "邀请码", "invite", "invite code", "doubao", "xiaodou",
    "字节", "AI 助理", "AI个人助理", "个人助理",
)

SOURCE_LABELS = {
    "bilibili_search": "B站搜索",
    "bilibili_desc": "B站视频简介",
    "bilibili_comment": "B站评论",
    "community_json": "社区共享",
    "community_x": "社区共享 · X",
    "community_note": "社区共享 · 小红书",
    "weibo": "微博",
    "zhihu": "知乎",
    "tieba": "贴吧",
    "wechat": "微信公众号",
    "xiaohongshu": "小红书",
    "douyin": "抖音",
    "douban": "豆瓣小组",
    "douban_topic": "豆瓣小组 · 讨论",
    "douban_comment": "豆瓣小组 · 评论",
    "reddit": "Reddit",
    "reddit_post": "Reddit · 帖子",
    "reddit_comment": "Reddit · 评论",
    "quora": "Quora",
    "quora_answer": "Quora · 回答",
    "other_community": "社区",
}

# 社区搜索直达链接：既用于采集抓取，也用于前端「去社区找码」入口
# 每项：(source key, 显示名, 搜索 URL 模板 {q}, 页面 Referer)
COMMUNITY_SEARCHES: list[tuple[str, str, str, str]] = [
    ("weibo", "微博", "https://s.weibo.com/weibo?q={q}", "https://s.weibo.com/"),
    ("zhihu", "知乎", "https://www.zhihu.com/search?type=content&q={q}", "https://www.zhihu.com/"),
    ("tieba", "贴吧", "https://tieba.baidu.com/f/search/res?isnew=1&kw={q}", "https://tieba.baidu.com/"),
    ("wechat", "微信公众号", "https://weixin.sogou.com/weixin?type=2&query={q}", "https://weixin.sogou.com/"),
    ("xiaohongshu", "小红书", "https://www.xiaohongshu.com/search_result?keyword={q}", "https://www.xiaohongshu.com/"),
    ("douyin", "抖音", "https://www.douyin.com/search/{q}", "https://www.douyin.com/"),
    ("douban", "豆瓣小组", "https://www.douban.com/group/search?cat=1013&q={q}", "https://www.douban.com/group/"),
    ("reddit", "Reddit", "https://www.reddit.com/search/?q={q}", "https://www.reddit.com/"),
    ("quora", "Quora", "https://www.quora.com/search?q={q}", "https://www.quora.com/"),
]


def now_cst() -> datetime:
    return datetime.now(CST)


# 第三方授权 Cookie：由 app.refresh() 在每轮采集前从加密存储注入。
# 这里只是模块级变量；明文仅存在于进程内存，不写日志、不落盘。
_AUTH_COOKIES: dict[str, str] = {}


def set_auth_cookies(cookies: dict[str, str] | None) -> None:
    """注入本轮采集可用的授权 Cookie（可能为空）。"""
    global _AUTH_COOKIES
    _AUTH_COOKIES = dict(cookies or {})


# 抓取配置：由 app.refresh() 在每轮采集前从管理后台配置注入。
# 未注入时使用模块内默认值，保证 collector 单独运行也可工作。
_CRAWL_CONFIG: dict = {}


def set_crawl_config(cfg: dict | None) -> None:
    """注入管理后台配置的抓取参数（关键词 / 广告过滤 / 内容识别开关）。"""
    global _CRAWL_CONFIG
    _CRAWL_CONFIG = dict(cfg or {})


def _source_config(name: str) -> dict:
    """取某个源的抓取配置（缺省为开启 + 内置关键词）。"""
    defaults = {
        "bilibili": {
            "enabled": True,
            "keywords": BILI_SEARCH_KEYWORDS,
            "filterAds": True,
            "adKeywords": [],
            "scanTitle": True,
            "scanDesc": True,
            "scanComments": True,
            "maxVideos": BILI_VIDEO_POOL,
            "commentWorkers": BILI_COMMENT_WORKERS,
        },
        "reddit": {
            "enabled": True,
            "keywords": REDDIT_SEARCH_KEYWORDS,
            "filterAds": True,
            "adKeywords": [],
            "scanPosts": True,
            "scanComments": True,
            "maxPosts": 25,
        },
        "quora": {
            "enabled": True,
            "keywords": QUORA_SEARCH_KEYWORDS,
            "filterAds": True,
            "adKeywords": [],
            "maxPosts": 25,
        },
    }
    node = defaults.get(name, {})
    user = (_CRAWL_CONFIG.get(name) or {}) if isinstance(_CRAWL_CONFIG.get(name), dict) else {}
    merged = dict(node)
    merged.update({k: v for k, v in user.items() if v is not None})
    return merged


def _cookie_for(url: str) -> str:
    """按域名匹配授权 Cookie。只做后缀匹配，避免把微博 Cookie 发给知乎。"""
    low = (url or "").lower()
    for key, value in _AUTH_COOKIES.items():
        domain = {
            "weibo": "weibo.com", "zhihu": "zhihu.com", "tieba": "baidu.com",
            "wechat": "weixin.qq.com", "xiaohongshu": "xiaohongshu.com",
            "douyin": "douyin.com", "douban": "douban.com", "bilibili": "bilibili.com",
            "reddit": "reddit.com", "quora": "quora.com",
        }.get(key, "")
        if domain and domain in low:
            return value
    return ""


def http_get(url: str, *, referer: str | None = None, timeout: int = 20) -> str:
    cmd = ["curl", "-sL", "--max-time", str(timeout), "-A", UA]
    if referer:
        cmd += ["-H", f"Referer: {referer}"]
    cookie = _cookie_for(url)
    if cookie:
        cmd += ["-H", f"Cookie: {cookie}"]
    cmd.append(url)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 8)
        return out.stdout or ""
    except subprocess.TimeoutExpired:
        return ""


def http_json(url: str, *, referer: str | None = None, timeout: int = 15) -> Any:
    raw = http_get(url, referer=referer, timeout=timeout)
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


@dataclass
class CodeRecord:
    """一条邀请码记录。"""

    code: str
    source: str = "unknown"
    source_label: str = ""
    source_url: str = ""
    author: str = ""
    title: str = ""
    posted_at: str = ""
    posted_at_utc: str = ""
    reply_count: int = 0
    status: str = "unknown"          # available / expired / used / unknown
    status_note: str = ""
    expire_at: int = 0
    verified: bool = False
    first_seen: str = ""
    seen_count: int = 1
    extra: dict = field(default_factory=dict)
    sharer: dict = field(default_factory=dict)
    # 每个命中来源的详情（多源命中时前端可逐个查看，含各自回复评论）
    hits: list = field(default_factory=list)
    # 分类：auto 自动采集 / site 站内分享 / external 站外分享
    category: str = "auto"
    # 发布者填写的描述（站内码可编辑，其他人可查看）
    description: str = ""

    def key(self) -> str:
        return self.code.upper()

    def source_hit(self) -> dict:
        """把本条记录整理成一个命中来源详情。"""
        comments = list(self.extra.get("comments") or [])
        return {
            "source": self.source,
            "label": self.source_label or SOURCE_LABELS.get(self.source, "社区"),
            "url": self.source_url,
            "author": self.author,
            "title": self.title,
            "posted_at": self.posted_at,
            "reply_count": self.reply_count,
            "comments": comments,
            "user_submitted": bool(self.extra.get("user_submitted")),
        }

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("extra", None)
        # 没有分享者信息时不下发空字段
        if not d.get("sharer"):
            d.pop("sharer", None)
        return d


def _is_relevant(text: str) -> bool:
    low = text.lower()
    return any(h.lower() in low for h in RELEVANT_HINTS)


def extract_codes(text: str) -> list[str]:
    """从文本中抽取候选邀请码，先匹配官方 M- 形式，再匹配纯 6 位。"""
    found: list[str] = []
    for m in OFFICIAL_CODE_RE.finditer(text):
        found.append(m.group(1))
    stripped = OFFICIAL_CODE_RE.sub(" ", text)
    for m in CODE_RE.finditer(stripped):
        candidate = m.group(1)
        if candidate in NOISE:
            continue
        if not any(ch.isdigit() for ch in candidate):
            continue
        if not any(ch.isalpha() for ch in candidate):
            continue
        found.append(candidate)
    out: list[str] = []
    for c in found:
        if c not in out:
            out.append(c)
    return out


# --------------------------------------------------------------------------- #
# 广告过滤：命中任一广告关键词即判定为广告内容，不从中提取邀请码
# --------------------------------------------------------------------------- #

DEFAULT_AD_KEYWORDS = [
    "广告", "推广", "赞助", "恰饭", "商单", "广子",
    "下单", "购买", "优惠券", "返现", "返利", "领券",
    "淘口令", "拼多多", "淘宝", "京东", "加微信", "扫码加",
    "代刷", "刷单", "进群领", "点击链接", "福利领取",
]


def is_ad(text: str, ad_keywords: Iterable[str] | None = None) -> bool:
    """判断一段文本是否为广告。关键词可由管理后台配置覆盖。"""
    if not text:
        return False
    words = list(ad_keywords) if ad_keywords is not None else DEFAULT_AD_KEYWORDS
    low = text.lower()
    return any(str(w).strip().lower() in low for w in words if str(w).strip())


# --------------------------------------------------------------------------- #
# 源 1：B 站搜索
# --------------------------------------------------------------------------- #

BILI_SEARCH_KEYWORDS = [
    "小豆邀请码",
    "小豆 邀请码",
    "豆包 小豆 邀请码",
    "小豆 邀请码 分享",
    "小豆",
    "小豆 助理",
    "豆包小豆",
    "小豆 体验",
]

# 视频池上限与评论抓取并发度
BILI_VIDEO_POOL = 60
BILI_COMMENT_WORKERS = 10


def fetch_bilibili_video_pool(
    keyword: str,
    page: int = 1,
    *,
    filter_ads: bool = True,
    ad_keywords: Iterable[str] | None = None,
    scan_title: bool = True,
) -> tuple[list[CodeRecord], dict[str, str]]:
    """抓取搜索页，返回该页的码记录与相关视频池。

    filter_ads  是否过滤标题里的广告内容
    scan_title  是否从标题识别邀请码（关闭时仅收集视频池供简介/评论识别）
    """
    url = (
        "https://search.bilibili.com/all?keyword="
        + urllib.parse.quote(keyword)
        + f"&page={page}"
    )
    raw = http_get(url, referer="https://search.bilibili.com/")
    if not raw:
        return [], {}
    records: list[CodeRecord] = []
    pool: dict[str, str] = {}
    pattern = re.compile(
        r'href="//www\.bilibili\.com/video/(BV[0-9A-Za-z]+)/?"[^>]*>\s*'
        r'<h3[^>]*title="((?:[^"\\]|\\.)*)"'
    )
    for match in pattern.finditer(raw):
        bvid, raw_title = match.groups()
        title = html.unescape(re.sub(r"</?em[^>]*>", "", raw_title)).strip()
        if not _is_relevant(title):
            continue
        ad = filter_ads and is_ad(title, ad_keywords)
        pool.setdefault(bvid, title)
        if not scan_title or ad:
            continue
        for code in extract_codes(title):
            records.append(
                CodeRecord(
                    code=code,
                    source="bilibili_search",
                    source_label=SOURCE_LABELS["bilibili_search"],
                    source_url=f"https://www.bilibili.com/video/{bvid}/",
                    author="B站UP主",
                    title=title,
                )
            )
    return records, pool


def fetch_bilibili_video_detail(
    bvid: str,
    *,
    filter_ads: bool = True,
    ad_keywords: Iterable[str] | None = None,
    scan_desc: bool = True,
) -> tuple[list[CodeRecord], int]:
    """通过 B 站官方 view 接口读取视频标题与简介，识别其中的邀请码。

    返回 (记录列表, aid)；aid 供评论区接口作为 oid 使用。
    """
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    data = http_json(url, referer=f"https://www.bilibili.com/video/{bvid}/")
    if not isinstance(data, dict) or data.get("code") != 0:
        return [], 0
    info = data.get("data") or {}
    try:
        aid = int(info.get("aid") or 0)
    except (TypeError, ValueError):
        aid = 0
    if not scan_desc:
        return [], aid
    title = str(info.get("title") or "").strip()
    desc = str(info.get("desc") or "").strip()
    text = " ".join(p for p in (title, desc) if p)
    if not text or (filter_ads and is_ad(text, ad_keywords)):
        return [], aid
    records: list[CodeRecord] = []
    for code in extract_codes(text):
        records.append(
            CodeRecord(
                code=code,
                source="bilibili_desc",
                source_label=SOURCE_LABELS["bilibili_desc"],
                source_url=f"https://www.bilibili.com/video/{bvid}/",
                author="B站UP主",
                title=title or desc[:120],
            )
        )
    return records, aid


# --------------------------------------------------------------------------- #
# 源 2：B 站视频评论区
# --------------------------------------------------------------------------- #

def fetch_bilibili_comments(
    bvid: str,
    oid: str | int,
    *,
    filter_ads: bool = True,
    ad_keywords: Iterable[str] | None = None,
) -> list[CodeRecord]:
    url = (
        "https://api.bilibili.com/x/v2/reply/main"
        f"?type=1&oid={oid}&mode=3&next=0&ps=20"
    )
    data = http_json(url, referer=f"https://www.bilibili.com/video/{bvid}/")
    if not isinstance(data, dict) or data.get("code") != 0:
        return []
    replies = (data.get("data") or {}).get("replies") or []
    records: list[CodeRecord] = []
    for reply in replies:
        if not isinstance(reply, dict):
            continue
        message = reply.get("content", {}).get("message", "") or ""
        # 评论命中广告关键词则整条跳过（含其邀请码）
        if filter_ads and is_ad(message, ad_keywords):
            continue
        author = (reply.get("member") or {}).get("uname", "") or ""
        rpid = reply.get("rpid")
        ctime = reply.get("ctime")
        posted = ""
        if ctime:
            posted = datetime.fromtimestamp(ctime, CST).strftime("%Y-%m-%d %H:%M:%S")
        reply_count = int(reply.get("rcount", 0) or 0)
        # 有回复的评论，抓一层子回复，供前端「查看回复」展示
        sub_replies: list[dict] = []
        if reply_count > 0 and rpid:
            sub_url = (
                "https://api.bilibili.com/x/v2/reply/reply"
                f"?type=1&oid={bvid}&root={rpid}&ps=20&pn=1"
            )
            sub_data = http_json(sub_url, referer=f"https://www.bilibili.com/video/{bvid}/")
            if isinstance(sub_data, dict) and sub_data.get("code") == 0:
                for sub in (sub_data.get("data") or {}).get("replies") or []:
                    if not isinstance(sub, dict):
                        continue
                    sub_msg = sub.get("content", {}).get("message", "") or ""
                    if filter_ads and is_ad(sub_msg, ad_keywords):
                        continue
                    sub_author = (sub.get("member") or {}).get("uname", "") or ""
                    sub_ctime = sub.get("ctime")
                    sub_posted = (
                        datetime.fromtimestamp(sub_ctime, CST).strftime("%Y-%m-%d %H:%M:%S")
                        if sub_ctime else ""
                    )
                    sub_replies.append({
                        "author": sub_author, "text": sub_msg, "posted_at": sub_posted,
                    })
        for code in extract_codes(message):
            records.append(
                CodeRecord(
                    code=code,
                    source="bilibili_comment",
                    source_label=SOURCE_LABELS["bilibili_comment"],
                    source_url=f"https://www.bilibili.com/video/{bvid}/?replyId={rpid}",
                    author=author,
                    title=message[:120],
                    posted_at=posted,
                    reply_count=reply_count,
                    extra={"comments": [{"author": author, "text": message, "posted_at": posted}] + sub_replies},
                )
            )
    return records


def collect_bilibili() -> list[CodeRecord]:
    """按配置的关键词搜索视频，再识别标题 / 简介 / 评论区的邀请码。"""
    cfg = _source_config("bilibili")
    if not cfg.get("enabled", True):
        return []
    keywords = list(cfg.get("keywords") or BILI_SEARCH_KEYWORDS)
    filter_ads = bool(cfg.get("filterAds", True))
    ad_keywords = list(cfg.get("adKeywords") or DEFAULT_AD_KEYWORDS)
    scan_title = bool(cfg.get("scanTitle", True))
    scan_desc = bool(cfg.get("scanDesc", True))
    scan_comments = bool(cfg.get("scanComments", True))
    max_videos = int(cfg.get("maxVideos", BILI_VIDEO_POOL))
    comment_workers = int(cfg.get("commentWorkers", BILI_COMMENT_WORKERS))

    records: list[CodeRecord] = []
    video_pool: dict[str, str] = {}

    def search_job(keyword: str) -> tuple[list[CodeRecord], dict[str, str]]:
        out: list[CodeRecord] = []
        pool: dict[str, str] = {}
        for page in (1, 2):
            try:
                recs, vids = fetch_bilibili_video_pool(
                    keyword, page,
                    filter_ads=filter_ads, ad_keywords=ad_keywords, scan_title=scan_title,
                )
            except Exception:
                continue
            out.extend(recs)
            for bvid, title in vids.items():
                pool.setdefault(bvid, title)
        return out, pool

    if keywords:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for chunk, vids in pool.map(search_job, keywords):
                records.extend(chunk)
                for bvid, title in vids.items():
                    video_pool.setdefault(bvid, title)

    # 视频池按相关度排序后截断，优先抓取小豆相关度高的视频
    ranked = sorted(
        video_pool.items(),
        key=lambda kv: (-sum(h in kv[1] for h in ("小豆", "豆包", "邀请码")), kv[0]),
    )[:max_videos]

    def video_job(item: tuple[str, str]) -> list[CodeRecord]:
        bvid, _ = item
        out: list[CodeRecord] = []
        aid = 0
        if scan_desc or scan_comments:
            try:
                desc_recs, aid = fetch_bilibili_video_detail(
                    bvid, filter_ads=filter_ads, ad_keywords=ad_keywords,
                    scan_desc=scan_desc,
                )
                out.extend(desc_recs)
            except Exception:
                pass
        if scan_comments:
            oid = aid or bvid  # 有 aid 用数字 oid，失败时回退 bvid
            try:
                out.extend(fetch_bilibili_comments(
                    bvid, oid, filter_ads=filter_ads, ad_keywords=ad_keywords,
                ))
            except Exception:
                pass
        return out

    if ranked:
        with ThreadPoolExecutor(max_workers=comment_workers) as pool:
            for chunk in pool.map(video_job, ranked):
                records.extend(chunk)
    return records


# --------------------------------------------------------------------------- #
# 源 3：社区共享 JSON 快照
# --------------------------------------------------------------------------- #

COMMUNITY_FEEDS = [
    ("https://good1uck.github.io/xiaodou-codes/codes.json", "community_x"),
    ("https://paipiange.github.io/xiaodou-codes/codes.json", "community_x"),
    (
        "https://raw.githubusercontent.com/tranger1234/xiaodou-invite-codes/HEAD/data.json",
        "community_note",
    ),
    (
        "https://raw.githubusercontent.com/CCCcccxxxrrr/xiaodou-codes/HEAD/codes.json",
        "community_x",
    ),
]


def _platform_label(url: str, fallback: str = "社区共享") -> str:
    """根据原文链接域名推断平台，用于来源标签。"""
    if "xiaohongshu.com" in url:
        return "社区共享 · 小红书"
    if "x.com" in url or "twitter.com" in url:
        return "社区共享 · X"
    if "doubao.com" in url:
        return "官方分享页"
    if "bilibili.com" in url:
        return "B站"
    return fallback


def _parse_good_format(data: Any) -> list[CodeRecord]:
    records: list[CodeRecord] = []
    if not isinstance(data, dict):
        return records
    for row in data.get("codes") or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().upper()
        if not code:
            continue
        url = row.get("postUrl") or row.get("officialUrl") or ""
        records.append(
            CodeRecord(
                code=code,
                source="community_json",
                source_label=_platform_label(url, "社区共享"),
                source_url=url,
                author=row.get("author") or "社区用户",
                title=row.get("note") or "",
                posted_at=row.get("postedAt") or "",
                posted_at_utc=row.get("postedAtUtc") or "",
                reply_count=int(row.get("replyCount", 0) or 0),
                status=row.get("status") or "unknown",
                extra={"upstream_status": row.get("status") or ""},
            )
        )
    return records


def _parse_note_format(data: Any) -> list[CodeRecord]:
    records: list[CodeRecord] = []
    if not isinstance(data, dict):
        return records
    for row in data.get("codes") or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().upper()
        if not code:
            continue
        found_at = row.get("foundAt")
        posted = ""
        if isinstance(found_at, (int, float)):
            posted = datetime.fromtimestamp(found_at / 1000, CST).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        records.append(
            CodeRecord(
                code=code,
                source="community_json",
                source_label=SOURCE_LABELS["community_note"],
                source_url=row.get("sourceUrl") or "",
                author=row.get("sourceName") or "社区用户",
                title=row.get("snippet") or "",
                posted_at=posted,
                status="unknown",
            )
        )
    return records


def _parse_flat_list(data: Any) -> list[CodeRecord]:
    """解析扁平数组格式的社区数据。

    形如 [{"code":"LK2B9N","platform":"X","publishedAt":"...","replies":0,"url":"..."}]
    """
    records: list[CodeRecord] = []
    if not isinstance(data, list):
        return records
    for row in data:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().upper()
        if not code:
            continue
        posted = str(row.get("publishedAt") or "")
        posted_utc = ""
        if posted:
            try:
                dt = datetime.fromisoformat(posted)
                posted_utc = dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                posted = dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                posted_utc = ""
        platform = str(row.get("platform") or "社区")
        url = row.get("url") or ""
        records.append(
            CodeRecord(
                code=code,
                source="community_json",
                source_label=_platform_label(url, f"社区共享 · {platform}"),
                source_url=url,
                author=str(row.get("author") or "社区用户").lstrip("@"),
                posted_at=posted,
                posted_at_utc=posted_utc,
                reply_count=int(row.get("replies", 0) or 0),
                status="unknown",
            )
        )
    return records


def fetch_community_feeds() -> list[CodeRecord]:
    records: list[CodeRecord] = []

    def job(item: tuple[str, str]) -> list[CodeRecord]:
        url, source = item
        data = http_json(url)
        if not data:
            return []
        if isinstance(data, list):
            parsed = _parse_flat_list(data)
        elif source == "community_note":
            parsed = _parse_note_format(data)
        else:
            parsed = _parse_good_format(data)
        for rec in parsed:
            rec.source = source
            rec.source_label = SOURCE_LABELS.get(source) or rec.source_label or "社区共享"
        return parsed

    with ThreadPoolExecutor(max_workers=4) as pool:
        for chunk in pool.map(job, COMMUNITY_FEEDS):
            records.extend(chunk)
    return records


# --------------------------------------------------------------------------- #
# 源 4：社区公开搜索页（微博 / 知乎 / 贴吧 / 微信公众号 / 小红书 / 抖音）
#
# 这些平台多数需要登录态，匿名抓取通常拿不到正文；即便拿到，页面里的
# 6 位串也大多是脚本哈希等噪音。因此这里抓到候选后，一律用官方 oracle
# 前置校验，只有通过官方接口的真码才进入结果集，避免污染列表。
# 若某平台返回登录墙，则自然产出 0 条，不影响其它源。
# --------------------------------------------------------------------------- #

def fetch_community_search_pages() -> list[CodeRecord]:
    q = urllib.parse.quote("小豆邀请码")

    def job(item: tuple[str, str, str, str]) -> list[CodeRecord]:
        source, label, template, referer = item
        url = template.format(q=q)
        raw = http_get(url, referer=referer, timeout=18)
        if not raw or "小豆" not in raw:
            return []
        # 只取「小豆/邀请码/豆包」上下文附近出现的码，进一步降噪
        candidates: list[str] = []
        for match in re.finditer(r"(小豆|邀请码|豆包)", raw):
            window = raw[max(0, match.start() - 120) : match.start() + 200]
            for code in extract_codes(window):
                if code not in candidates:
                    candidates.append(code)
        if not candidates:
            return []

        # 官方接口前置校验：只保留真实存在的码
        results: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            for code, res in zip(candidates, pool.map(official_verify, candidates)):
                results[code] = res

        records: list[CodeRecord] = []
        for code, res in results.items():
            if not res.get("verified"):
                continue
            expired = bool(res.get("expired"))
            records.append(
                CodeRecord(
                    code=code,
                    source=source,
                    source_label=label,
                    source_url=url.replace("{q}", q),
                    author=label,
                    title=f"来自{label}公开搜索结果",
                    status="expired" if expired else "available",
                    status_note="官方接口显示已过期" if expired else "官方接口校验有效",
                    verified=True,
                    expire_at=int(res.get("expire_at") or 0),
                )
            )
        return records

    # reddit/quora 有各自的专用采集器，通用页面抓取跳过以免重复请求
    generic = [item for item in COMMUNITY_SEARCHES if item[0] not in ("reddit", "quora")]
    all_records: list[CodeRecord] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(job, generic):
            all_records.extend(chunk)
    return all_records


# --------------------------------------------------------------------------- #
# 源 4b：Reddit（PullPush 归档 API + Reddit 官方 JSON 双通道）
#
# Reddit 官方 JSON 在部分网络环境会被限流，PullPush（归档站）作为稳定兜底。
# 两条通道都只取「小豆 / 豆包 / invite / doubao」上下文里的码，并统一经
# 官方 oracle 前置校验，避免英文文本里大量 6 位噪音串污染结果。
# --------------------------------------------------------------------------- #

REDDIT_SEARCH_KEYWORDS = [
    "xiaodou invite code",
    "doubao xiaodou invite",
    "小豆邀请码",
    "doubao invite code",
    "xiaodou doubao AI",
]

REDDIT_PULLPUSH = "https://api.pullpush.io/reddit/search/"
REDDIT_JSON = "https://www.reddit.com/search.json"


def _reddit_posts(keyword: str, limit: int) -> list[dict]:
    """获取帖子：优先 PullPush，失败或为空再试官方 JSON。"""
    posts: list[dict] = []
    data = http_json(
        REDDIT_PULLPUSH + "submission/?q=" + urllib.parse.quote(keyword)
        + f"&size={limit}&sort=desc",
        timeout=18,
    )
    if isinstance(data, dict):
        for item in data.get("data") or []:
            if isinstance(item, dict):
                posts.append(item)
    if not posts:
        data = http_json(
            REDDIT_JSON + "?q=" + urllib.parse.quote(keyword)
            + f"&limit={limit}&sort=new&type=link",
            referer="https://www.reddit.com/",
            timeout=12,
        )
        if isinstance(data, dict):
            for child in ((data.get("data") or {}).get("children") or []):
                if isinstance(child, dict) and child.get("kind") == "t3":
                    posts.append(child.get("data") or {})
    return posts[:limit]


def _reddit_comment_texts(post_id: str, permalink: str, limit: int = 20) -> list[dict]:
    """抓取帖子评论正文（PullPush 优先，官方兜底）。"""
    out: list[dict] = []
    data = http_json(
        REDDIT_PULLPUSH + "comment/?link_id=" + urllib.parse.quote(post_id)
        + f"&size={limit}&sort=desc",
        timeout=18,
    )
    if isinstance(data, dict):
        for item in data.get("data") or []:
            if isinstance(item, dict):
                out.append({
                    "text": str(item.get("body") or ""),
                    "author": str(item.get("author") or ""),
                    "created_utc": item.get("created_utc"),
                })
    if not out and permalink:
        url = "https://www.reddit.com" + permalink + ".json?limit=" + str(limit)
        data = http_json(url, referer="https://www.reddit.com/", timeout=12)
        if isinstance(data, list) and len(data) > 1:
            listing = (data[1].get("data") or {}).get("children") or []
            for child in listing:
                d = child.get("data") or {}
                out.append({
                    "text": str(d.get("body") or ""),
                    "author": str(d.get("author") or ""),
                    "created_utc": d.get("created_utc"),
                })
    return out


def _fmt_utc(value: Any) -> str:
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).astimezone(CST).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except (TypeError, ValueError, OSError):
        return ""


def _verify_candidates(candidates: list[str]) -> dict[str, dict]:
    """批量官方校验候选码（带缓存），返回 {code: result}。"""
    results: dict[str, dict] = {}
    unique = [c for c in dict.fromkeys(candidates) if c]
    if not unique:
        return results
    with ThreadPoolExecutor(max_workers=6) as pool:
        for code, res in zip(unique, pool.map(official_verify, unique)):
            results[code] = res
    return results


def collect_reddit() -> list[CodeRecord]:
    """按配置关键词搜索 Reddit，抓取帖子/评论中的邀请码（官方校验前置）。"""
    cfg = _source_config("reddit")
    if not cfg.get("enabled", True):
        return []
    keywords = list(cfg.get("keywords") or REDDIT_SEARCH_KEYWORDS)
    filter_ads = bool(cfg.get("filterAds", True))
    ad_keywords = list(cfg.get("adKeywords") or DEFAULT_AD_KEYWORDS)
    scan_posts = bool(cfg.get("scanPosts", True))
    scan_comments = bool(cfg.get("scanComments", True))
    limit = max(5, min(100, int(cfg.get("maxPosts", 25))))

    contexts: dict[str, dict] = {}

    def add_candidates(text: str, meta: dict) -> None:
        if not text or (filter_ads and is_ad(text, ad_keywords)):
            return
        if not _is_relevant(text):
            return
        for code in extract_codes(text):
            prev = contexts.get(code)
            if not prev or len(text) > len(prev.get("_text", "")):
                item = dict(meta)
                item["_text"] = text
                contexts[code] = item

    def keyword_job(keyword: str) -> None:
        for post in _reddit_posts(keyword, limit):
            permalink = str(post.get("permalink") or "")
            post_id = str(post.get("id") or "")
            url = "https://www.reddit.com" + permalink if permalink.startswith("/") else permalink
            title = str(post.get("title") or "")
            selftext = str(post.get("selftext") or "")
            author = str(post.get("author") or "") or "Reddit 用户"
            created = post.get("created_utc")
            if scan_posts:
                meta = {
                    "source": "reddit_post", "url": url, "author": author,
                    "title": title, "posted_at": _fmt_utc(created),
                    "reply_count": int(post.get("num_comments") or 0),
                }
                add_candidates(title, meta)
                add_candidates(selftext, meta)
            if scan_comments and post_id:
                for cm in _reddit_comment_texts(post_id, permalink):
                    meta = {
                        "source": "reddit_comment",
                        "url": url,
                        "author": cm["author"] or author,
                        "title": title,
                        "posted_at": _fmt_utc(cm.get("created_utc") or created),
                        "reply_count": 0,
                        "comments": [{
                            "author": cm["author"], "text": cm["text"][:200],
                            "posted_at": _fmt_utc(cm.get("created_utc")),
                        }],
                    }
                    add_candidates(cm["text"], meta)

    if keywords:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(keyword_job, keywords))

    ordered = sorted(contexts.items(), key=lambda kv: -len(kv[1].get("_text", "")))[:80]
    verified = _verify_candidates([code for code, _ in ordered])

    records: list[CodeRecord] = []
    for code, meta in ordered:
        res = verified.get(code) or {}
        if not res.get("verified"):
            continue
        expired = bool(res.get("expired"))
        extra = {}
        if meta.get("comments"):
            extra["comments"] = meta["comments"]
        records.append(
            CodeRecord(
                code=code,
                source=meta["source"],
                source_label=SOURCE_LABELS[meta["source"]],
                source_url=meta["url"],
                author=meta["author"],
                title=meta["title"][:120],
                posted_at=meta["posted_at"],
                reply_count=meta.get("reply_count", 0),
                status="expired" if expired else "available",
                status_note="官方接口显示已过期" if expired else "官方接口校验有效",
                verified=True,
                expire_at=int(res.get("expire_at") or 0),
                extra=extra,
            )
        )
    return records


# --------------------------------------------------------------------------- #
# 源 4c：Quora（搜索页 + 搜索引擎站点检索双通道）
#
# Quora 匿名抓取常被登录墙拦截，因此：
#   - 搜索页在用户授权 Cookie 存在时自动带上（见 _cookie_for）
#   - 用 Bing site:quora.com 摘要发现公开回答片段作为兜底
#   - 候选一律经官方 oracle 校验，英文 6 位噪音串不会入库
# --------------------------------------------------------------------------- #

QUORA_SEARCH_KEYWORDS = [
    "xiaodou invite code",
    "doubao xiaodou invite code",
    "小豆邀请码",
    "doubao invite code quora",
]

QUORA_SEARCH = "https://www.quora.com/search?q="
QUORA_BING = "https://www.bing.com/search?format=rss&q=site%3Aquora.com+"


def _quora_text_candidates(raw: str) -> list[str]:
    """从 HTML/RSS 文本里取小豆上下文附近的候选码。"""
    if not raw:
        return []
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(urllib.parse.unquote(text))
    found: list[str] = []
    for match in re.finditer(r"(xiaodou|doubao|小豆|invite)", text, flags=re.I):
        window = text[max(0, match.start() - 100): match.start() + 200]
        for code in extract_codes(window):
            if code not in found:
                found.append(code)
    return found


def collect_quora() -> list[CodeRecord]:
    """按配置关键词搜索 Quora，抓取公开回答中的邀请码（官方校验前置）。"""
    cfg = _source_config("quora")
    if not cfg.get("enabled", True):
        return []
    keywords = list(cfg.get("keywords") or QUORA_SEARCH_KEYWORDS)
    filter_ads = bool(cfg.get("filterAds", True))
    ad_keywords = list(cfg.get("adKeywords") or DEFAULT_AD_KEYWORDS)
    limit = max(5, min(100, int(cfg.get("maxPosts", 25))))

    contexts: dict[str, dict] = {}

    def add(code: str, url: str, title: str) -> None:
        if code not in contexts:
            contexts[code] = {"url": url, "title": title or "Quora 回答"}

    def keyword_job(keyword: str) -> None:
        q = urllib.parse.quote(keyword)
        raw = http_get(QUORA_SEARCH + q, referer="https://www.quora.com/", timeout=15)
        if raw and not (filter_ads and is_ad(raw, ad_keywords)):
            for code in _quora_text_candidates(raw):
                add(code, QUORA_SEARCH + q, keyword)
        rss = http_get(QUORA_BING + q, timeout=15)
        if rss:
            items = re.findall(r"<item>(.*?)</item>", rss, flags=re.S | re.I)[:limit]
            for item in items:
                title_m = re.search(r"<title>(.*?)</title>", item, flags=re.S | re.I)
                link_m = re.search(r"<link>(.*?)</link>", item, flags=re.S | re.I)
                desc_m = re.search(r"<description>(.*?)</description>", item, flags=re.S | re.I)
                title = html.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip() if title_m else ""
                url = html.unescape(link_m.group(1)).strip() if link_m else (QUORA_SEARCH + q)
                snippet = desc_m.group(1) if desc_m else ""
                if filter_ads and is_ad(title + " " + snippet, ad_keywords):
                    continue
                for code in _quora_text_candidates(title + " " + snippet):
                    add(code, url, title)
                if "quora.com" in url:
                    page = http_get(url, referer="https://www.quora.com/", timeout=12)
                    if page and not (filter_ads and is_ad(page, ad_keywords)):
                        for code in _quora_text_candidates(page):
                            add(code, url, title)

    if keywords:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(keyword_job, keywords))

    ordered = list(contexts.items())[:80]
    verified = _verify_candidates([code for code, _ in ordered])
    records: list[CodeRecord] = []
    for code, meta in ordered:
        res = verified.get(code) or {}
        if not res.get("verified"):
            continue
        expired = bool(res.get("expired"))
        records.append(
            CodeRecord(
                code=code,
                source="quora_answer",
                source_label=SOURCE_LABELS["quora_answer"],
                source_url=meta["url"],
                author="Quora 用户",
                title=meta["title"][:120],
                status="expired" if expired else "available",
                status_note="官方接口显示已过期" if expired else "官方接口校验有效",
                verified=True,
                expire_at=int(res.get("expire_at") or 0),
            )
        )
    return records


# --------------------------------------------------------------------------- #
# 源 5：豆瓣小组（讨论搜索 + 话题详情评论区）
#
# 豆瓣对匿名抓取限流很严（短时间多次请求会触发「登录跳转」墙），因此：
#   - 自带长 TTL 缓存（默认 15 分钟），即使站点每 5 秒刷新也不会反复打豆瓣
#   - 每次最多抓少量关键词 / 话题，请求之间加延迟
#   - 抓到候选码一律用官方 oracle 前置校验，避免页面噪音污染
#   - 任一环节被限流就自然产出 0 条，不影响其它源
# --------------------------------------------------------------------------- #

DOUBAN_SEARCH_KEYWORDS = [
    "小豆 邀请码",
    "豆包 小豆 邀请码",
]

DOUBAN_MAX_TOPICS = 8  # 每轮最多进入详情页的话题数
DOUBAN_CACHE_TTL = 900  # 秒；豆瓣自带缓存，避免高频刷新打爆

_douban_cache: dict = {"at": 0.0, "records": []}

# 豆瓣对 curl 默认 UA 敏感，补语言头可显著提高匿名命中率
DOUBAN_HEADERS = ["-H", "Accept-Language: zh-CN,zh;q=0.9"]


def _douban_get(url: str, referer: str = "https://www.douban.com/group/") -> str:
    cmd = ["curl", "-sL", "--max-time", "18", "-A", UA] + DOUBAN_HEADERS
    if referer:
        cmd += ["-H", f"Referer: {referer}"]
    cookie = _cookie_for(url)
    if cookie:
        cmd += ["-H", f"Cookie: {cookie}"]
    cmd.append(url)
    try:
        raw = subprocess.run(cmd, capture_output=True, text=True, timeout=26).stdout or ""
    except subprocess.TimeoutExpired:
        return ""
    # 命中登录墙 / 风控页直接视为空，避免误采
    if "登录跳转" in raw or "有异常请求" in raw or "sec.douban.com" in raw:
        return ""
    return raw


def fetch_douban_topic_list(keyword: str) -> list[tuple[str, str]]:
    """讨论搜索（cat=1013），返回 [(话题ID, 标题)]。"""
    url = (
        "https://www.douban.com/group/search?cat=1013&q="
        + urllib.parse.quote(keyword)
    )
    raw = _douban_get(url)
    if not raw:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    pattern = re.compile(
        r'href="https?://www\.douban\.com/group/topic/(\d+)/?"[^>]*>(.*?)</a>',
        re.S,
    )
    for m in pattern.finditer(raw):
        tid = m.group(1)
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if tid in seen:
            continue
        seen.add(tid)
        out.append((tid, title))
    return out[:DOUBAN_MAX_TOPICS]


def _clean_douban_text(raw_html: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(text).strip()


def fetch_douban_topic_detail(topic_id: str, title: str = "") -> list[CodeRecord]:
    """抓话题详情页：正文里的码，以及每条回复里的码（附回复评论上下文）。"""
    url = f"https://www.douban.com/group/topic/{topic_id}/"
    raw = _douban_get(url)
    if not raw:
        return []
    records: list[CodeRecord] = []

    # 正文：#link-report 里的 .topic-richtext / .topic-content
    body = ""
    body_m = re.search(
        r'<div[^>]*id="link-report"[^>]*>(.*?)</div>\s*</div>',
        raw, re.S,
    )
    if not body_m:
        body_m = re.search(
            r'<div[^>]*class="[^"]*topic-richtext[^"]*"[^>]*>(.*?)</div>',
            raw, re.S,
        )
    if body_m:
        body = _clean_douban_text(body_m.group(1))

    def add_from(text: str, is_comment: bool, reply: dict | None = None) -> None:
        if not _is_relevant(text) and not _is_relevant(title):
            return
        for code in extract_codes(text):
            comments = []
            if is_comment and reply:
                comments = [{
                    "author": reply.get("author", ""),
                    "text": reply.get("text", ""),
                    "posted_at": reply.get("posted_at", ""),
                }]
            extra: dict = {}
            if comments:
                extra["comments"] = comments
            records.append(
                CodeRecord(
                    code=code,
                    source="douban_comment" if is_comment else "douban_topic",
                    source_label=(
                        SOURCE_LABELS["douban_comment"] if is_comment
                        else SOURCE_LABELS["douban_topic"]
                    ),
                    source_url=url,
                    author=(reply or {}).get("author", "") if is_comment else "豆瓣用户",
                    title=(reply or {}).get("text", "")[:120] if is_comment else (title or body[:120]),
                    posted_at=(reply or {}).get("posted_at", "") if is_comment else "",
                    extra=extra,
                )
            )

    add_from(body, False)

    # 评论区：直接定位每条回复的正文节点，再向前回溯作者与时间，避免嵌套 div 干扰。
    content_re = re.compile(
        r'<(?:div|span|p)[^>]*class="[^"]*(?:reply-content|comment-content|short)[^"]*"[^>]*>(.*?)</(?:div|span|p)>',
        re.S,
    )
    for cm in content_re.finditer(raw):
        text = _clean_douban_text(cm.group(1))
        if not text or not extract_codes(text):
            continue
        # 在该回复正文之前的一段窗口里找最近的作者 / 时间（取最后一个匹配）
        window = raw[max(0, cm.start() - 500):cm.start()]
        author = ""
        author_ms = re.findall(
            r'class="[^"]*(?:reply-author|comment-info)[^"]*"[^>]*>.*?>?\s*([^\s<][^<]*?)\s*</a>',
            window, re.S,
        )
        if not author_ms:
            author_ms = re.findall(r'class="[^"]*(?:reply-author|author)[^"]*"[^>]*>\s*([^<]+)', window, re.S)
        if author_ms:
            author = author_ms[-1].strip()
        posted = ""
        time_ms = re.findall(
            r'class="[^"]*(?:reply-time|comment-time|time)[^"]*"[^>]*>\s*([^<]+)',
            window, re.S,
        )
        if time_ms:
            posted = time_ms[-1].strip()
        add_from(text, True, {"author": author, "text": text, "posted_at": posted})

    return records


def collect_douban() -> list[CodeRecord]:
    """带长 TTL 缓存的豆瓣采集，失败 / 限流安全降级为空。"""
    now = time.time()
    if now - _douban_cache["at"] < DOUBAN_CACHE_TTL and _douban_cache["records"]:
        return list(_douban_cache["records"])

    candidates: list[CodeRecord] = []
    for kw in DOUBAN_SEARCH_KEYWORDS:
        try:
            topics = fetch_douban_topic_list(kw)
        except Exception:
            topics = []
        time.sleep(1.2)  # 请求间延迟，降低触发风控概率
        for tid, title in topics:
            # 搜索结果标题里若直接带码，先收一条
            if extract_codes(title):
                for code in extract_codes(title):
                    candidates.append(
                        CodeRecord(
                            code=code,
                            source="douban_topic",
                            source_label=SOURCE_LABELS["douban_topic"],
                            source_url=f"https://www.douban.com/group/topic/{tid}/",
                            title=title,
                            author="豆瓣用户",
                        )
                    )
            try:
                candidates.extend(fetch_douban_topic_detail(tid, title))
            except Exception:
                pass
            time.sleep(1.0)

    if not candidates:
        # 空结果也缓存较短时间，避免每 5 秒反复打豆瓣
        _douban_cache["at"] = now
        _douban_cache["records"] = []
        return []

    # 官方接口前置校验，只保留真码
    codes: list[str] = []
    for rec in candidates:
        if rec.code not in codes:
            codes.append(rec.code)
    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for code, res in zip(codes, pool.map(official_verify, codes)):
            results[code] = res

    verified: list[CodeRecord] = []
    for rec in candidates:
        res = results.get(rec.code, {})
        if not res.get("verified"):
            continue
        expired = bool(res.get("expired"))
        rec.verified = True
        rec.status = "expired" if expired else "available"
        rec.status_note = "官方接口显示已过期" if expired else "官方接口校验有效"
        rec.expire_at = int(res.get("expire_at") or 0)
        verified.append(rec)

    _douban_cache["at"] = now
    _douban_cache["records"] = verified
    return list(verified)


# --------------------------------------------------------------------------- #
# 源 6：豆包官方接口校验
# --------------------------------------------------------------------------- #

OFFICIAL_INFO_API = (
    "https://activity.doubao.com/alice/ug/campaign/onboarding/invite_code/info/"
)


# 官方接口校验额度有限（每账号每天约 10 次量级），加 TTL 缓存避免高频抓取打爆额度。
# 5 分钟内同一码复用结果；过期时间临近的码缩短缓存，保证状态能及时翻转。
_VERIFY_CACHE: dict[str, tuple[float, dict]] = {}
_VERIFY_TTL = 300  # 秒


def official_verify(code: str) -> dict:
    """带 TTL 缓存的官方校验，避免高频抓取打爆额度。"""
    now = time.time()
    cached = _VERIFY_CACHE.get(code)
    if cached and now - cached[0] < _VERIFY_TTL:
        return cached[1]
    result = _official_verify_uncached(code)
    # 已过期的码缓存短一些，便于抢到新码后状态及时更新
    ttl = _VERIFY_TTL
    if result.get("verified") and not result.get("expired") and result.get("expire_at"):
        left = result["expire_at"] - now
        ttl = min(ttl, max(30, int(left / 2)))
    _VERIFY_CACHE[code] = (now, result)
    return result


def _official_verify_uncached(code: str) -> dict:
    """真正调用豆包官方邀请页接口。M-XXXXXX 形式，接口只接受 share_id。"""
    share_id = code if code.startswith("M-") else f"M-{code}"
    payload = json.dumps({"share_id": share_id})
    cmd = [
        "curl", "-s", "--max-time", "12", "-A", UA,
        "-X", "POST", OFFICIAL_INFO_API,
        "-H", "Content-Type: application/json",
        "-H", f"Referer: https://activity.doubao.com/ug/invite-share/{share_id}",
        "-d", payload,
    ]
    try:
        raw = subprocess.run(
            cmd, capture_output=True, text=True, timeout=20
        ).stdout
        data = json.loads(raw)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, TypeError):
        return {"verified": False, "reason": "请求失败"}
    if not isinstance(data, dict):
        return {"verified": False, "reason": "响应异常"}
    if data.get("code") == 0 and isinstance(data.get("data"), dict):
        info = data["data"]
        expire_at = int(info.get("expire_at") or 0)
        real_code = str(info.get("code") or "")
        expired = bool(expire_at) and expire_at < int(time.time())
        return {
            "verified": True,
            "expire_at": expire_at,
            "real_code": real_code,
            "expired": expired,
            "reason": "",
        }
    return {"verified": False, "reason": str(data.get("msg") or "未知")}


# --------------------------------------------------------------------------- #
# 合并与状态判定
# --------------------------------------------------------------------------- #

UPSTREAM_STATUS_MAP = {
    "maybe_available": "unknown",
    "maybe_used": "used",
    "confirmed_used": "used",
}


def _append_hit(exist: CodeRecord, rec: CodeRecord) -> None:
    """把一条记录的来源详情并入命中列表（去重）。用户提交来源排最前。"""
    hit = rec.source_hit()
    # 用 (来源, 链接, 正文) 去重，避免同一条评论重复出现
    sig = (hit["source"], hit["url"], hit["title"])
    for old in exist.hits:
        if (old.get("source"), old.get("url"), old.get("title")) == sig:
            # 已存在则合并评论
            seen = {c.get("text") for c in old.get("comments", [])}
            for c in hit.get("comments", []):
                if c.get("text") not in seen:
                    old.setdefault("comments", []).append(c)
                    seen.add(c.get("text"))
            return
    if hit.get("user_submitted"):
        exist.hits.insert(0, hit)
    else:
        exist.hits.append(hit)


def merge_records(groups: Iterable[Iterable[CodeRecord]]) -> list[CodeRecord]:
    """按邀请码去重合并，保留信息最完整的一条，并汇总全部命中来源。"""
    merged: dict[str, CodeRecord] = {}
    for group in groups:
        for rec in group:
            if not rec.code:
                continue
            rec.code = rec.code.upper()
            key = rec.key()
            exist = merged.get(key)
            if exist is None:
                rec.first_seen = now_cst().strftime("%Y-%m-%d %H:%M:%S")
                # 归一化上游状态标签
                if rec.status in UPSTREAM_STATUS_MAP:
                    rec.extra.setdefault("upstream_status", rec.status)
                    rec.status = UPSTREAM_STATUS_MAP[rec.status]
                rec.hits = []
                _append_hit(rec, rec)
                merged[key] = rec
                continue
            exist.seen_count += 1
            _append_hit(exist, rec)
            # 用户提交的码优先标注来源（比社区快照更可信）
            if rec.extra.get("user_submitted"):
                exist.source = rec.source
                exist.source_label = rec.source_label
                exist.category = rec.category
                exist.status = rec.status
                exist.status_note = rec.status_note
                exist.verified = True
                # 用户提交优先：作者展示分享者，站外保留原文链接、站内清空来源
                exist.author = rec.author
                exist.source_url = rec.source_url
                exist.extra.pop("upstream_status", None)
                exist.extra["user_submitted"] = True
                if rec.sharer:
                    exist.sharer = rec.sharer
            # 同源多条时也保留更具体的来源标签
            elif len(rec.source_label) > len(exist.source_label):
                exist.source_label = rec.source_label
            # 补齐缺失字段
            if not exist.source_url and rec.source_url:
                exist.source_url = rec.source_url
                if not exist.source_label:
                    exist.source_label = rec.source_label
            if not exist.author and rec.author:
                exist.author = rec.author
            if not exist.posted_at and rec.posted_at:
                exist.posted_at = rec.posted_at
                exist.posted_at_utc = rec.posted_at_utc
            if rec.reply_count > exist.reply_count:
                exist.reply_count = rec.reply_count
            if not exist.title and rec.title:
                exist.title = rec.title
            # 多来源命中说明更可能是真码
            if exist.source != rec.source:
                exist.extra.setdefault("also_seen", [])
                if rec.source not in exist.extra["also_seen"]:
                    exist.extra["also_seen"].append(rec.source)
                # 保留更具体的来源标签（如「社区共享 · 小红书」优于「社区共享」）
                # 用户提交的来源优先级最高，不被社区快照覆盖
                if not exist.extra.get("user_submitted") and len(rec.source_label) > len(exist.source_label):
                    exist.source_label = rec.source_label
                if (
                    not exist.extra.get("user_submitted")
                    and exist.source == "community_json"
                    and rec.source != "community_json"
                ):
                    exist.source = rec.source
    return list(merged.values())


def finalize_status(records: list[CodeRecord], verify_limit: int = 400) -> list[CodeRecord]:
    """用官方接口校验一批码，并结合上游状态与时间给出最终状态。

    状态优先级：官方接口 > 社区反馈 > 未知。
    """
    # 优先校验：社区标注可能可用的、较新的码
    candidates = sorted(
        records,
        key=lambda r: (
            0 if r.extra.get("upstream_status") == "maybe_available" else 1,
            r.posted_at_utc or "",
        ),
    )[:verify_limit]
    candidate_ids = {id(r) for r in candidates}

    def job(rec: CodeRecord) -> tuple[CodeRecord, dict]:
        return rec, official_verify(rec.code)

    with ThreadPoolExecutor(max_workers=12) as pool:
        for rec, result in pool.map(job, candidates):
            if result.get("verified"):
                rec.verified = True
                rec.expire_at = int(result.get("expire_at") or 0)
                rec.extra["real_code"] = result.get("real_code", "")
                if result.get("expired"):
                    rec.status = "expired"
                    rec.status_note = "官方接口显示已过期"
                else:
                    rec.status = "available"
                    expire = rec.expire_at
                    rec.status_note = (
                        "官方接口校验有效"
                        + (f"，{datetime.fromtimestamp(expire, CST):%m-%d %H:%M} 过期"
                           if expire else "")
                    )
            else:
                rec.status_note = ""
                rec.extra["official_reason"] = result.get("reason", "")

    # 未参与官方校验的记录，依据社区反馈给状态
    for rec in records:
        if id(rec) in candidate_ids:
            continue
        upstream = rec.extra.get("upstream_status", "")
        if upstream == "maybe_available":
            rec.status = "unknown"
            rec.status_note = "社区标注可能可用，官方接口未确认"
        elif upstream in ("maybe_used", "confirmed_used"):
            rec.status = "used"
            rec.status_note = "社区反馈已被使用" if upstream == "confirmed_used" else "社区反馈可能已被使用"
        else:
            rec.status = "unknown"
            rec.status_note = "未确认可用性"

    # 已校验但官方未确认的记录
    for rec in records:
        if id(rec) not in candidate_ids or rec.verified:
            continue
        upstream = rec.extra.get("upstream_status", "")
        if upstream == "maybe_available":
            rec.status = "unknown"
            rec.status_note = "社区标注可能可用，官方接口未确认"
        elif upstream in ("maybe_used", "confirmed_used"):
            rec.status = "used"
            rec.status_note = "社区反馈已被使用" if upstream == "confirmed_used" else "社区反馈可能已被使用"
        else:
            rec.status = "unknown"
            rec.status_note = "未确认可用性"

    order = {"available": 0, "unknown": 1, "used": 2, "expired": 3}
    # 先按状态分组，组内按发布时间倒序（新的在前）
    buckets: dict[str, list[CodeRecord]] = {}
    for rec in records:
        buckets.setdefault(rec.status, []).append(rec)
    ordered: list[CodeRecord] = []
    for st in sorted(buckets, key=lambda s: order.get(s, 9)):
        group = buckets[st]
        group.sort(key=lambda r: (r.posted_at_utc or "", r.code), reverse=True)
        ordered.extend(group)
    return ordered


def run_once(user_records: list[CodeRecord] | None = None) -> dict:
    """执行一轮完整采集。user_records 为用户提交并经官方校验的码。"""
    started = time.time()
    errors: list[str] = []

    def safe(name: str, fn):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            return []

    with ThreadPoolExecutor(max_workers=6) as pool:
        fut_search = pool.submit(safe, "bilibili", collect_bilibili)
        fut_community = pool.submit(safe, "community", fetch_community_feeds)
        fut_pages = pool.submit(safe, "community_pages", fetch_community_search_pages)
        fut_douban = pool.submit(safe, "douban", collect_douban)
        fut_reddit = pool.submit(safe, "reddit", collect_reddit)
        fut_quora = pool.submit(safe, "quora", collect_quora)
        search_records = fut_search.result()
        community_records = fut_community.result()
        page_records = fut_pages.result()
        douban_records = fut_douban.result()
        reddit_records = fut_reddit.result()
        quora_records = fut_quora.result()

    groups: list[list[CodeRecord]] = [
        search_records, community_records, page_records, douban_records,
        reddit_records, quora_records,
    ]
    if user_records:
        groups.append(user_records)
    merged = merge_records(groups)
    finalized = finalize_status(merged)

    counts: dict[str, int] = {}
    for rec in finalized:
        counts[rec.status] = counts.get(rec.status, 0) + 1

    payload = {
        "lastUpdated": now_cst().strftime("%Y-%m-%d %H:%M:%S 北京时间"),
        "lastUpdatedUtc": now_cst().isoformat(),
        "elapsed": round(time.time() - started, 1),
        "counts": {
            "total": len(finalized),
            "available": counts.get("available", 0),
            "unknown": counts.get("unknown", 0),
            "used": counts.get("used", 0),
            "expired": counts.get("expired", 0),
            "bilibili": len(search_records),
            "community": len(community_records),
            "community_pages": len(page_records),
            "douban": len(douban_records),
            "reddit": len(reddit_records),
            "quora": len(quora_records),
        },
        "errors": errors,
        "codes": [rec.to_dict() for rec in finalized],
    }
    return payload


if __name__ == "__main__":
    result = run_once()
    print(json.dumps(result["counts"], ensure_ascii=False, indent=2))
    print("errors:", result["errors"])
    for rec in result["codes"][:15]:
        print(f"  {rec['code']:10} {rec['status']:10} {rec['source_label']:14} {rec['title'][:40]}")
