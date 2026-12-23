"""元数据补全：Rotten Tomatoes（免 Key，抓搜索页 Tomatometer）+ TMDB/OMDb（需 Key，可选）。

免配置路径：本地 NFO/文件名 + RT 评分。IMDb 直连已被机器人墙拦截（202/401），
故无 Key 时 IMDb 分只取 NFO；配置 TMDB/OMDb Key 后补全 IMDb 分、中文名、海报。
"""
from __future__ import annotations
import os
from pathlib import Path
import requests
from .rottentomatoes import RottenTomatoesClient
from .scanner import MediaItem

TMDB_BASE = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p/w342"

class MetadataEnricher:
    def __init__(self, tmdb_key: str = "", omdb_key: str = "", cache_dir: str | Path = "~/.cache/nas-media-manager/posters"):
        self.tmdb_key = tmdb_key or os.environ.get("TMDB_API_KEY", "")
        self.omdb_key = omdb_key or os.environ.get("OMDB_API_KEY", "")
        self.cache_dir = Path(cache_dir).expanduser(); self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "NASMediaManager/0.1"
        self.rt = RottenTomatoesClient(log=print)

    @property
    def available(self) -> bool: return True  # RT 免 Key 始终可用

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
        if not results: return item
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
