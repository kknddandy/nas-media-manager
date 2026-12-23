"""字幕下载：OpenSubtitles REST API + SubDL，优先级 中英双语 > 中文 > 英文。

双语判定：候选的标题/release_name 含「简体&英文/繁体&英文/中英/dual/chs+eng」等标记，
或同时被标记为 chi+eng。下载保存到视频所在目录，命名与 Kodi 约定一致。
"""
from __future__ import annotations
import hashlib, io, os, re, zipfile
from pathlib import Path
import requests
from .scanner import MediaItem

DUAL_RE = re.compile(r"(简体|繁体|中英|双语|chs?\s*[+&、]\s*eng?|eng?\s*[+&、]\s*chs?|chinese\s*&\s*english|dual)", re.I)

def is_dual_text(text: str) -> bool: return bool(DUAL_RE.search(text or ""))

def candidate_score(c: dict) -> tuple[int, int]:
    """返回 (优先级, 语言偏好)：双语 3 > 中文 2 > 英文 1 > 其他 0。"""
    text = " ".join(str(c.get(k, "")) for k in ("title", "release_name", "name", "language", "lang"))
    lang = str(c.get("lang") or c.get("language") or "").lower()
    if is_dual_text(text) or lang in ("chs+eng", "chi+eng", "zh+en", "dual"):
        return (3, 2)
    if lang in ("chi", "zho", "zh", "chs", "cht", "cn") or "chinese" in lang:
        return (2, 2 if "cht" not in lang and "繁" not in text else 1)
    if lang in ("eng", "en", "english") or "english" in lang:
        return (1, 1)
    return (0, 0)

def rank_candidates(candidates: list[dict]) -> list[dict]:
    return sorted(candidates, key=lambda c: candidate_score(c), reverse=True)

def opensubtitles_hash(path: str) -> str:
    with open(path, "rb") as f:
        size = os.path.getsize(path)
        if size < 65536: return ""
        head = f.read(65536); f.seek(size - 65536); tail = f.read(65536)
    h = size
    for b in head + tail: h = (h + b) & 0xFFFFFFFFFFFFFFFF
    return f"{h & 0xFFFFFFFFFFFFFFFF:016x}"

def _save_bytes(data: bytes, dest: Path):
    if data[:2] == b"PK":  # zip 包（SubDL）
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith((".srt", ".ass", ".ssa"))]
            if not names: raise ValueError("zip 中无字幕文件")
            dest = dest.with_suffix(Path(names[0]).suffix)
            dest.write_bytes(z.read(names[0]))
    else:
        dest.write_bytes(data)
    return dest

class SubtitleDownloader:
    def __init__(self, opensubtitles_api_key: str = "", opensubtitles_username: str = "",
                 opensubtitles_password: str = "", subdl_api_key: str = ""):
        self.os_key = opensubtitles_api_key or os.environ.get("OPENSUBTITLES_API_KEY", "")
        self.os_user = opensubtitles_username or os.environ.get("OPENSUBTITLES_USERNAME", "")
        self.os_pass = opensubtitles_password or os.environ.get("OPENSUBTITLES_PASSWORD", "")
        self.subdl_key = subdl_api_key or os.environ.get("SUBDL_API_KEY", "")
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "NASMediaManager/0.1"
        self._os_token: str | None = None

    @property
    def configured(self) -> bool: return bool(self.os_key or self.subdl_key)

    # ---- OpenSubtitles ----
    def _os_login(self) -> bool:
        if not self.os_key or self._os_token: return bool(self._os_token)
        try:
            r = self.s.post("https://api.opensubtitles.org/api/v1/login",
                            headers={"Api-Key": self.os_key, "Content-Type": "application/json"},
                            json={"username": self.os_user, "password": self.os_pass}, timeout=20)
            if r.ok: self._os_token = r.json().get("token"); return bool(self._os_token)
        except Exception: pass
        return False

    def _os_search(self, item: MediaItem) -> list[dict]:
        if not self.os_key: return []
        self._os_login()
        headers = {"Api-Key": self.os_key, "Content-Type": "application/json"}
        if self._os_token: headers["Authorization"] = f"Bearer {self._os_token}"
        payload: dict = {"languages": ["chi", "zho", "eng"], "order_by": "download_count", "order_direction": "desc"}
        h = opensubtitles_hash(item.path)
        if h: payload["hash"] = h; payload["file_size"] = os.path.getsize(item.path)
        else: payload["query"] = item.title_en or item.show_name or Path(item.path).stem
        if item.kind == "episode": payload.update({"season_number": item.season or 0, "episode_number": item.episode or 0})
        try:
            r = self.s.post("https://api.opensubtitles.org/api/v1/subtitles", headers=headers, json=payload, timeout=30)
            if not r.ok: return []
            out = []
            for d in r.json().get("data", []):
                attr = d.get("attributes", {})
                out.append({"provider": "opensubtitles", "id": d.get("id"), "lang": (attr.get("language") or ""),
                            "title": attr.get("subtitle_file_name", ""), "release_name": attr.get("release", ""),
                            "format": attr.get("format", "srt")})
            return out
        except Exception: return []

    def _os_download(self, cand: dict, dest: Path) -> Path:
        headers = {"Api-Key": self.os_key, "Content-Type": "application/json"}
        if self._os_token: headers["Authorization"] = f"Bearer {self._os_token}"
        r = self.s.post("https://api.opensubtitles.org/api/v1/download", headers=headers,
                        json={"file_id": cand["id"]}, timeout=30)
        r.raise_for_status()
        link = r.json()["link"]
        data = self.s.get(link, timeout=30).content
        return _save_bytes(data, dest)

    # ---- SubDL ----
    def _subdl_search(self, item: MediaItem) -> list[dict]:
        if not self.subdl_key: return []
        params = {"api_key": self.subdl_key, "file_name": Path(item.path).name,
                  "film_name": item.title_en or item.show_name, "type": "tv" if item.kind == "episode" else "movie"}
        if item.year: params["year"] = item.year
        if item.kind == "episode":
            if item.season: params["season_number"] = item.season
            if item.episode: params["episode_number"] = item.episode
        try:
            r = self.s.get("https://api.subdl.com/api/v1/subtitles", params=params, timeout=30)
            if not r.ok: return []
            out = []
            for s in r.json().get("subtitles", []):
                out.append({"provider": "subdl", "lang": s.get("lang", ""), "title": s.get("name", ""),
                            "release_name": s.get("release_name", ""), "url": s.get("url", ""), "format": s.get("format", "srt")})
            return out
        except Exception: return []

    def _subdl_download(self, cand: dict, dest: Path) -> Path:
        url = cand.get("url", "")
        if not url: raise ValueError("SubDL 候选无下载地址")
        data = self.s.get(url, timeout=30).content
        return _save_bytes(data, dest)

    def _dest_name(self, video: Path, cand: dict) -> Path:
        score, _ = candidate_score(cand)
        lang = str(cand.get("lang") or "").lower()
        if score == 3:
            name = "繁体&英文" if ("繁" in cand.get("release_name", "") or "cht" in lang) else "简体&英文"
            return video.with_name(f"{video.stem}.{name}.srt")
        if score == 2: return video.with_name(f"{video.stem}.zh.srt")
        if score == 1: return video.with_name(f"{video.stem}.en.srt")
        return video.with_name(f"{video.stem}.{lang or 'und'}.srt")

    def download_for(self, item: MediaItem, log=print) -> str:
        """返回状态字符串：已下载路径 / 已存在 / 未配置 / 未找到。"""
        video = Path(item.path)
        if not self.configured:
            return "未配置字幕源（设置页填写 OpenSubtitles 或 SubDL API Key）"
        existing = item.external_subs
        if any(s.get("dual") for s in existing): return "已有双语字幕"
        if any(s.get("lang") in ("zh", "chs", "cht", "chi", "cn") for s in existing): return "已有中文字幕"
        candidates = rank_candidates(self._os_search(item) + self._subdl_search(item))
        for cand in candidates:
            if candidate_score(cand)[0] == 0: continue
            dest = self._dest_name(video, cand)
            if dest.exists(): return f"已存在: {dest.name}"
            try:
                saved = (self._os_download if cand["provider"] == "opensubtitles" else self._subdl_download)(cand, dest)
                log(f"  ✓ {video.name} → {saved.name} [{cand['provider']}]")
                return str(saved)
            except Exception as e:
                log(f"  ✗ {cand.get('provider')} 下载失败: {e}，尝试下一个候选")
        return "未找到合适字幕（双语/中文/英文）"
