"""元数据补全：Rotten Tomatoes（免 Key，抓搜索页 Tomatometer）+ TMDB/OMDb（需 Key，可选）。

免配置路径：本地 NFO/文件名 + RT 评分。IMDb 直连已被机器人墙拦截（202/401），
故无 Key 时 IMDb 分只取 NFO；配置 TMDB/OMDb Key 后补全 IMDb 分、中文名、海报。
"""
from __future__ import annotations
import os
from pathlib import Path
import requests
from .rottentomatoes import RottenTomatoesClient
from .zimuku import get_shared_client, register_log, unregister_log
from .scanner import MediaItem

TMDB_BASE = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p/w342"

class MetadataEnricher:
    def __init__(self, tmdb_key: str = "", omdb_key: str = "", cache_dir: str | Path = "~/.cache/nas-media-manager/posters", log=print):
        self.tmdb_key = tmdb_key or os.environ.get("TMDB_API_KEY", "")
        self.omdb_key = omdb_key or os.environ.get("OMDB_API_KEY", "")
        self.cache_dir = Path(cache_dir).expanduser(); self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "NASMediaManager/0.1"
        self.rt = RottenTomatoesClient(log=log)
        self.log = log
        register_log(log)  # 共享 zimuku 单例的日志经 sink 分发

    def close(self):
        unregister_log(self.log)

    @property
    def available(self) -> bool: return True  # RT 免 Key 始终可用

    _zh_cache: dict = {}
    _CN_RE = __import__("re").compile(r"^([\u4e00-\u9fff][\u4e00-\u9fff0-9：·\-—、（）() ]{1,29}?)(?=[\sA-Za-z0-9.《]|$)")
    _ZH_NOISE = __import__("re").compile(r"字幕|双语|特效|国配|译本|合集|部曲|系列|修复|重制|蓝光|珍藏|简繁|内嵌|匹配")

    def _zh_title_via_zimuku(self, item: MediaItem) -> str | None:
        """英文标题在 zimuku 搜字幕，从候选字幕标题投票提取中文名（免 Key）。"""
        query = item.title_en or item.show_name or ""
        if not query: return None
        ck = (query, item.year, item.kind)
        if ck in self._zh_cache: return self._zh_cache[ck]
        import re as _re
        name = None
        try:
            cands = get_shared_client().search(item)
            votes: dict[str, int] = {}
            def vote(run: str):
                # 噪音词截断：取第一个噪音词之前的部分（「黑客帝国四部曲双语特效字幕」→「黑客帝国」）
                m = self._ZH_NOISE.search(run)
                if m: run = run[:m.start()]
                run = run.strip(" ：·—、-（）()")
                run = run.rstrip("一二三四五六七八九十1234567890 ")  # 「黑客帝国四部曲」截断后残留的序号
                if 2 <= len(run) <= 15: votes[run] = votes.get(run, 0) + 1
            for cd in cands:
                t = cd.get("title", "")
                for m in self._CN_RE.finditer(t): vote(m.group(1))
                for m in _re.findall(r"[\u4e00-\u9fff][\u4e00-\u9fff0-9：·\-—、（）() ]{1,29}", t): vote(m)
                for m in _re.findall(r"《([^》]{2,15})》", t): vote(m)
            if votes:
                # 票数优先，平票取短（噪音残留通常更长）
                name = min(votes.items(), key=lambda kv: (-kv[1], len(kv[0])))[0]
        except Exception:
            pass
        self._zh_cache[ck] = name
        if name and not item.title_cn: item.title_cn = name
        return name

    def _tmdb(self, endpoint: str, **params) -> dict:
        if not self.tmdb_key: return {}
        try:
            r = self.session.get(f"{TMDB_BASE}/{endpoint}", params={"api_key": self.tmdb_key, **params}, timeout=15)
            return r.json() if r.ok else {}
        except Exception: return {}

    def _omdb_rating(self, imdb_id: str) -> float | None:
        if not self.omdb_key or not imdb_id: return None
        try:
            r = self.session.get("https://www.omdbapi.com/", params={"apikey": self.omdb_key, "i": imdb_id}, timeout=15)
            d = r.json()
            return float(d["imdbRating"]) if d.get("Response") == "True" and d.get("imdbRating") not in (None, "N/A") else None
        except Exception: return None

    def _download_poster(self, poster_path: str, key: str) -> str:
        if not poster_path: return ""
        dest = self.cache_dir / f"{key}.jpg"
        if dest.is_file(): return str(dest)
        try:
            r = self.session.get(f"https://image.tmdb.org/t/p/w500{poster_path}", timeout=20)
            if r.ok: dest.write_bytes(r.content); return str(dest)
        except Exception: pass
        return ""

    def enrich(self, item: MediaItem) -> MediaItem:
        # 1) 免 Key：Rotten Tomatoes Tomatometer
        try: self.rt.enrich(item)
        except Exception: pass
        # 1b) 免 Key：中文名（zimuku 候选标题投票，文件名/NFO 没有中文时）
        if not item.title_cn:
            try: self._zh_title_via_zimuku(item)
            except Exception: pass
        if not self.tmdb_key:
            if not item.imdb_rating and item.nfo_rating: item.imdb_rating = item.nfo_rating
            item.enriched = bool(item.rt_score or item.imdb_rating)
            return item
        # 2) 有 Key：TMDB 中文名/海报/类型 + OMDb 真实 IMDb 分
        query = item.title_en or item.show_name or ""
        year = item.year
        if item.kind == "movie":
            res = self._tmdb("search/movie", query=query, **({"year": year} if year else {}))
        else:
            res = self._tmdb("search/tv", query=item.show_name or query, **({"first_air_date_year": year} if year else {}))
        results = res.get("results") or []
        if not results:
            if not item.imdb_rating and item.nfo_rating: item.imdb_rating = item.nfo_rating
            item.enriched = True
            return item
        hit = results[0]
        item.tmdb_id = hit.get("id")
        item.imdb_id = item.imdb_id or item.nfo_imdb or ""
        item.overview = hit.get("overview") or item.nfo_plot or ""
        # 中文名：TMDB original_name 多为英文，中文名取 NFO / 文件名（已有则保留）
        if not item.title_cn and item.nfo_title and any("\u4e00" <= c <= "\u9fff" for c in item.nfo_title):
            item.title_cn = item.nfo_title
        # 评分：TMDB vote_average 作为 IMDb 分数近似（无 OMDb 时），有 OMDb 则用真实 IMDb
        if item.tmdb_id:
            det = self._tmdb(f"{'movie' if item.kind=='movie' else 'tv'}/{item.tmdb_id}", language="zh-CN")
            if det:
                if det.get("original_title") and item.kind == "movie": item.title_en = det["original_title"]
                if det.get("original_name") and item.kind == "episode": item.show_name = det["original_name"]
                if not item.title_cn and det.get("name") and any("\u4e00" <= c <= "\u9fff" for c in det["name"]):
                    item.title_cn = det["name"]
                item.genres = [g["name"] for g in det.get("genres", []) if isinstance(g, dict)]
                if det.get("overview"): item.overview = det["overview"]
                ext = self._tmdb(f"{'movie' if item.kind=='movie' else 'tv'}/{item.tmdb_id}/external_ids")
                item.imdb_id = item.imdb_id or ext.get("imdb_id") or ""
                if not item.poster:
                    item.poster = self._download_poster(det.get("poster_path", ""), f"{item.kind}-{item.tmdb_id}")
            if hit.get("vote_average"):
                item.imdb_rating = round(float(hit["vote_average"]), 1)
        rating = self._omdb_rating(item.imdb_id)
        if rating: item.imdb_rating = rating
        elif item.nfo_rating: item.imdb_rating = item.nfo_rating
        item.enriched = True
        return item
