"""Rotten Tomatoes 评分（免 API Key，抓搜索页）。

RT 搜索结果行 <search-page-media-row> 自带分数属性，无需进详情页：
- 电影：release-year="2010" tomatometer-score="86"
- 剧集：startyear="2024" tomatometerscore="94"
按年份精确匹配优先，其次取第一个有分数的同名条目。IMDb 直连已被机器人墙
拦截（202/401），故免配置评分以 Tomatometer 为主，TMDB/OMDb 有 Key 时补充 IMDb 分。
"""
from __future__ import annotations
import html as _html
import re
import requests
from .scanner import MediaItem

ROW_RE = re.compile(r'<search-page-media-row([^>]*)>(.*?)</search-page-media-row>', re.S)

def _attr(attrs: str, *names: str) -> str:
    for n in names:
        m = re.search(rf'{re.escape(n)}="([^"]*)"', attrs)
        if m: return m.group(1)
    return ""

def parse_search_page(html: str) -> list[dict]:
    """解析 RT 搜索页，返回 [{title, year, score, url, poster}]（score 为整数百分比或 None）。"""
    out = []
    for attrs, body in ROW_RE.findall(html or ""):
        href = re.search(r'href="(https://www\.rottentomatoes\.com/(?:tv|m)/[^"]+)"', body)
        if not href: continue
        title_m = re.search(r'data-qa="info-name"[^>]*>\s*([^<]+)', body)
        year_s = _attr(attrs, "release-year", "startyear", "releaseyear", "startYear")
        score_s = _attr(attrs, "tomatometer-score", "tomatometerscore")
        poster_m = re.search(r'<img[^>]*src="(https://resizing\.flixster\.com/[^"]+)"', body)
        try: year = int(year_s) if year_s.isdigit() else None
        except Exception: year = None
        try: score = int(score_s) if score_s.isdigit() else None
        except Exception: score = None
        out.append({"title": _html.unescape(title_m.group(1).strip()) if title_m else "",
                    "year": year, "score": score, "url": href.group(1),
                    "poster": poster_m.group(1) if poster_m else ""})
    return out

def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (s or "").lower())

def _big_poster_url(thumb: str) -> str:
    """RT 缩略图 fit-in/80x126 改写为 500x750 大图（CDN 忽略签名与尺寸绑定，实测 200）。"""
    return re.sub(r"/fit-in/\d+x\d+/", "/fit-in/500x750/", thumb) if thumb else ""

class RottenTomatoesClient:
    def __init__(self, log=print):
        self.log = log
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9"})

    def search(self, item: MediaItem) -> list[dict]:
        query = (item.show_name or item.title_en) if item.kind == "episode" else (item.title_en or item.show_name)
        if not query: return []
        try:
            r = self.s.get("https://www.rottentomatoes.com/search",
                           params={"search": query}, timeout=20)
            if not r.ok: return []
        except Exception as e:
            self.log(f"RT 搜索失败: {e}"); return []
        rows = parse_search_page(r.text)
        # 年份精确匹配优先（有无分数都行，海报也要用），且要求标题相近，避免拿到同年份其他片的评分/海报
        if item.year:
            exact = [x for x in rows if x["year"] == item.year]
            if exact:
                q = _norm_title(query)
                titled = [x for x in exact if _norm_title(x["title"]) and (_norm_title(x["title"]) in q or q in _norm_title(x["title"]))]
                return titled or exact
        return [x for x in rows if x["score"] is not None] or rows

    def enrich(self, item: MediaItem) -> MediaItem:
        rows = self.search(item)
        if not rows: return item
        top = rows[0]
        if top["score"] is not None:
            item.rt_score = top["score"]
        item.rt_url = top.get("url") or item.rt_url
        if not item.poster and top.get("poster"):
            item.poster = self._download_poster(top["poster"])
        return item

    def _download_poster(self, thumb: str) -> str:
        """下载 500×750 海报到缓存（按 RT 页面 URL 哈希命名），失败返回空串。"""
        import hashlib, os
        from pathlib import Path
        url = _big_poster_url(thumb)
        cache = Path(os.environ.get("NAS_MEDIA_POSTER_CACHE", "~/.cache/nas-media-manager/posters")).expanduser()
        cache.mkdir(parents=True, exist_ok=True)
        dest = cache / f"rt-{hashlib.md5(url.encode()).hexdigest()[:12]}.jpg"
        if dest.is_file() and dest.stat().st_size > 1024: return str(dest)
        try:
            r = self.s.get(url, timeout=20)
            if r.ok and len(r.content) > 1024:
                dest.write_bytes(r.content); return str(dest)
        except Exception as e:
            self.log(f"RT 海报下载失败: {e}")
        return ""
