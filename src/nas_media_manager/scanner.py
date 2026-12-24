"""NAS 媒体库扫描：文件名解析、ffprobe、Kodi .nfo、字幕/海报伴随文件发现。"""
from __future__ import annotations
import json, os, re, subprocess, xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

VIDEO_EXTS = {".mkv", ".mp4", ".m2ts", ".ts", ".avi", ".mov", ".wmv", ".webm", ".flv", ".m4v"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup", ".pgs"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
POSTER_NAMES = ["poster", "folder", "thumb", "cover", "artwork", "movie", "tvshow"]

NOISE = re.compile(r"\b(1080p|2160p|4k|uhd|720p|480p|bluray|blu-ray|webrip|web-dl|webdl|hdrip|dvdrip|hdtv|brrip|remux|hevc|x265|x264|h\.?264|h\.?265|avc|10bit|10-bit|8bit|aac|ac3|dts|ddp|dd5\.?1|eac3|truehd|atmos|hdr10|hdr|dv|dolby|vision|yts|rarbg|tgx|ettv|silence|bone|galaxy|world|publichd|amiable|world|complete|proper|repack|extended|uncut|director'?s?\s*cut|imax|multi|dual|subs?|chinese|english|eng|chi|chs|cht|cmct|diy|hdy|tbs|gxyd|hdsky|our|mteam|hdkorea|joy|fgt|kc|flux|eth el|ethel|rarbg|yify|amzn|nf|dsnp|hmax|atvp|hulu|web)\b", re.I)
YEAR_RE = re.compile(r"\((\d{4})\)|\[(\d{4})\]|(?<![0-9])((?:19|20)\d{2})(?![0-9])")
SE_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,3})\b")
S_RE = re.compile(r"[Ss](\d{1,2})\b(?!.*[Ee]\d)")

def _clean(s: str) -> str:
    s = re.sub(r"[\[\(\{].*?[\]\)\}]", " ", s)
    s = s.replace(".", " ").replace("_", " ").replace("-", " ")
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s

def parse_year(name: str) -> int | None:
    m = YEAR_RE.search(name)
    if not m: return None
    y = int(next(g for g in m.groups() if g))
    return y if 1900 <= y <= 2100 else None

def extract_cn(name: str) -> str | None:
    """提取文件名中的中文片段（括号内或前置中文）。"""
    m = re.search(r"\[([^\[\]]*[\u4e00-\u9fff][^\[\]]*)\]", name)
    if m: return m.group(1).strip()
    m = re.search(r"^([\u4e00-\u9fff][^\.\[\(\-]{1,30}?)(?:[.\-\s]|$)", name)
    if m: return m.group(1).strip()
    return None

def parse_title(stem: str, year: int | None) -> tuple[str, str | None]:
    """返回 (英文标题, 中文标题)。英文标题从噪音词清洗后取年份之前部分。"""
    cn = extract_cn(stem)
    s = stem
    if year and f"({year})" in s: s = s.replace(f"({year})", " ")
    s = NOISE.sub(" ", s)
    s = re.sub(r"\b(5\.1|7\.1|2\.0|5 1|7 1|DD|HD|UHD|BONE|Tigole|Silence|RCVR|MrTentsaw)\b", " ", s, flags=re.I)
    # 取第一个年份前的部分，避免取到发布组
    parts = re.split(r"\b(?:19|20)\d{2}\b", s, maxsplit=1)
    s = parts[0] if parts else s
    s = _clean(s)
    # 去掉结尾的数字序号残留（Part/Vol/III 等保留）
    return s, cn

SEQUEL_WORDS = {"identity", "supremacy", "ultimatum", "legacy", "betrayal", "revenge", "redemption",
                "rises", "reloaded", "revolutions", "covenant", "resurrection", "romulus", "prometheus",
                "awakens", "jedi", "returns", "strikes", "empire", "force", "hope", "phoenix", "endgame",
                "infinity", "war", "age", "kingdom", "world", "day", "night", "hour", "warrior", "fighter",
                "hunter", "killer", "destroyer", "rebirth", "reloaded", "rise", "fall", "return", "revenge"}

def series_key(title_en: str, title_cn: str | None, year: int | None) -> str:
    """电影系列分组键：去掉 Part/Vol/序号与续集后缀词（如 Identity/Supremacy/Covenant）后归一化。"""
    t = (title_en or title_cn or "").strip().lower()
    t = re.sub(r"\b(part|vol\.?|volume|chapter|book)\s*[:.]?\s*[ivx\d]+\b", "", t)
    t = re.sub(r"\s+(?:ii|iii|iv|v|vi|vii|viii|ix|x)$", "", t)
    t = re.sub(r"\s*\d+\s*$", "", t)
    t = re.sub(r"[:\-–—].*$", "", t).strip()
    words = t.split()
    while words and words[-1] in SEQUEL_WORDS:
        words.pop()
    if words and len(words[-1]) > 3 and words[-1].endswith("s") and not words[-1].endswith("ss"):
        words[-1] = words[-1][:-1]
    return " ".join(words)

@dataclass
class MediaItem:
    path: str
    kind: str = "movie"  # movie | episode
    title_en: str = ""
    title_cn: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    show_name: str = ""       # TV 剧名（英文/原始）
    show_cn: str | None = None
    size: int = 0
    added: str = ""           # ISO，文件 mtime（NAS 无 birth time）
    duration_sec: float | None = None
    video_codec: str = ""
    video_profile: str = ""
    resolution: str = ""
    pix_fmt: str = ""
    fps: str = ""
    bitrate: str = ""
    hdr: str = ""
    audio: list = field(default_factory=list)   # [{codec, channels, layout, language, bitrate}]
    embedded_subs: list = field(default_factory=list)
    external_subs: list = field(default_factory=list)  # [{path, lang, label, dual}]
    poster: str = ""          # 本地海报路径
    nfo_title: str = ""
    nfo_original: str = ""
    nfo_rating: float | None = None
    nfo_plot: str = ""
    nfo_imdb: str = ""
    tmdb_id: int | None = None
    imdb_id: str = ""
    imdb_rating: float | None = None
    rt_score: int | None = None      # Rotten Tomatoes Tomatometer（百分比，免 Key 抓取）
    rt_url: str = ""
    overview: str = ""
    genres: list = field(default_factory=list)
    enriched: bool = False

    @property
    def display_title(self) -> str:
        if self.kind == "episode":
            base = self.title_cn or self.title_en or self.show_name
            ep = f"S{self.season:02d}E{self.episode:02d}" if self.season and self.episode else ""
            return f"{base} {ep}".strip()
        return self.title_cn or self.title_en or Path(self.path).stem

    def to_dict(self): return asdict(self)

def parse_kodi_nfo(path: Path) -> dict:
    """只解析 Kodi XML 根（<movie>/<tvshow>/<episodedetails>），release-note .nfo 返回空。"""
    try:
        tree = ET.parse(path); root = tree.getroot()
    except Exception:
        return {}
    if root.tag not in ("movie", "tvshow", "episodedetails"):
        return {}
    def txt(tag):
        e = root.find(tag); return (e.text or "").strip() if e is not None and e.text else ""
    def flt(tag):
        try: return float(txt(tag))
        except Exception: return None
    genres = [g.text.strip() for g in root.findall("genre") if g.text]
    return {"title": txt("title"), "originaltitle": txt("originaltitle"),
            "rating": flt("rating"), "plot": txt("plot"), "year": int(txt("year")) if txt("year").isdigit() else None,
            "imdb": txt("imdb_id") or txt("uniqueid[@type='imdb']"),
            "genres": genres, "premiered": txt("premiered")}

def _lang_of_sub(p: Path) -> tuple[str, str, bool]:
    stem = p.stem
    dual = bool(re.search(r"(简体|繁体|中英|双语|chs?\s*[+&、]\s*eng?|eng?\s*[+&、]\s*chs?|chinese\s*&\s*english|dual)", stem, re.I))
    m = re.search(r"\.(zh|chs|cht|cn|chi|eng|en|ita|fre|ger|spa|jpn|kor|rus|de|fr|es|ja|ko|pt|nl|hi|ar|th|vie|pol|tur|ukr|dan|nor|fin|gre|por|ind|mal|msa|urd|heb|ces|hun|ell|hrv|srp|rom|bul|slk|slv|uk|zh-cn|zh-tw|zh-hans|zh-hant|zho|yue)(?:\.|$)", stem + ".")
    code = m.group(1).lower() if m else ""
    label = {"zh": "中文", "chs": "简体中文", "cht": "繁体中文", "chi": "中文", "cn": "中文", "eng": "English", "en": "English",
             "ita": "意大利语", "fre": "法语", "ger": "德语", "spa": "西班牙语", "jpn": "日语", "kor": "韩语", "rus": "俄语",
             "de": "德语", "fr": "法语", "es": "西班牙语", "ja": "日语", "ko": "韩语"}.get(code, code.upper() if code else "未知")
    if dual: label = "中英双语"
    return code or "und", label, dual

def find_external_subs(video: Path) -> list:
    """同目录、stem 与视频同前缀（视频 stem 或其首段）的字幕，避免误收相邻集。
    前缀匹配要求完整前缀或点号边界：S01E01 不会误收 S01E010 的字幕。"""
    out = []
    if not video.parent.is_dir():
        return out
    full = video.stem.lower()
    first = full.split(".")[0]
    is_ep = bool(SE_RE.search(video.stem))
    def _match(p: Path) -> bool:
        ps, pn = p.stem.lower(), p.name.lower()
        if ps == full or ps.startswith(full + ".") or pn.startswith(full + "."):
            return True
        # 首段回退（如 Movie.chs.srt 对 Movie.2010.mkv）：仅电影、且字幕 stem 只两段（首段+语言），
        # 避免 Movie.2010Extra.chs.srt 这类不同影片被误收；剧集首段是剧名，会误收整季其他集
        if not is_ep and first != full and len(ps.split(".")) == 2 and ps.split(".")[0] == first:
            return True
        return False
    for base in (video.parent, video.parent.parent):  # 同目录 + 上级目录（松散字幕放根目录的情况）
        if not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if not p.is_file() or p.suffix.lower() not in SUB_EXTS:
                continue
            if _match(p):
                code, label, dual = _lang_of_sub(p)
                entry = {"path": str(p), "lang": code, "label": label, "dual": dual}
                if entry not in out:
                    out.append(entry)
    return out

def find_poster(video: Path, search_root: Path | None = None) -> str:
    cands: list[Path] = []
    parent = video.parent
    for name in POSTER_NAMES:
        for ext in IMAGE_EXTS:
            cands.append(parent / f"{name}{ext}")
    # 与视频同名的图片
    for ext in IMAGE_EXTS:
        cands.append(parent / f"{video.stem}{ext}")
    # 上级目录（剧集 poster.jpg），但必须在媒体根内，避免拿到 /mnt/NAS 或更上层的无关图片
    for up in [parent.parent, parent.parent.parent]:
        if up and str(up).startswith(str(search_root or "/nonexistent")):
            for name in POSTER_NAMES:
                for ext in IMAGE_EXTS:
                    cands.append(up / f"{name}{ext}")
    for c in cands:
        if c.is_file(): return str(c)
    return ""

def probe(path: str, timeout: int = 30) -> dict:
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json",
                            "-show_format", "-show_streams", path],
                           capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout else {}
    except Exception:
        return {}

def _channels(layout: str, n: int) -> str:
    return {"1": "Mono", "2": "Stereo", "6": "5.1", "8": "7.1", "4": "4.0"}.get(str(n), layout or f"{n}ch")

NUMERIC_STEM_RE = re.compile(r"^\d{1,4}$")

def plan_numeric_renames(root: Path, kind: str) -> list[tuple[Path, Path, list[Path]]]:
    """纯数字文件名（如 1.mp4）→ 按目录名重建：[(旧路径, 新路径, 伴随文件)]。

    电影：文件夹名即标题；剧集：文件夹名 + SxxExx（季未知用 S01，集号取数字文件名）。
    已存在同名目标则跳过（防覆盖）。"""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "$RECYCLE.BIN")
        d = Path(dirpath)
        if d == root: continue
        folder = d.name
        for fn in sorted(filenames):
            p = d / fn
            if p.suffix.lower() not in VIDEO_EXTS or not NUMERIC_STEM_RE.match(p.stem): continue
            if kind == "movie":
                new_stem = folder
            else:
                sm = S_RE.search(folder)
                season = int(sm.group(1)) if sm else 1
                base = re.sub(r"\.S\d{1,2}$", "", folder)
                new_stem = f"{base}.S{season:02d}E{int(p.stem):02d}"
            new = p.with_name(new_stem + p.suffix)
            if new.exists() or new == p: continue
            sidecars = [f for f in d.iterdir() if f.is_file()
                        and (f.stem == p.stem or f.name.startswith(p.stem + "."))
                        and f.suffix.lower() != p.suffix.lower()]
            out.append((p, new, sidecars))
    return out

def apply_numeric_renames(plan: list[tuple[Path, Path, list[Path]]]) -> int:
    """执行重命名（含伴随字幕/NFO 同步改名），返回成功数。"""
    moved = 0
    for old, new, sidecars in plan:
        try:
            old.rename(new)
            for sc in sidecars:
                suffix = sc.name[len(old.stem):]  # 「1.chs.srt」→「.chs.srt」
                target = new.with_name(new.stem + suffix)
                if target.exists(): continue  # 不覆盖已存在的伴随文件
                sc.rename(target)
            moved += 1
        except OSError:
            pass
    return moved

def build_item(path: str, kind: str, show_name: str = "", show_cn: str | None = None, search_root: str | None = None) -> MediaItem:
    p = Path(path); st = p.stat()
    year = parse_year(p.stem)
    m = SE_RE.search(p.stem)
    season = episode = None
    if kind == "episode" and m:
        season, episode = int(m.group(1)), int(m.group(2))
    elif kind == "episode" and not m:
        sm = S_RE.search(p.stem)
        season = int(sm.group(1)) if sm else None
    title_en, title_cn = parse_title(p.stem, year)
    # 纯数字文件名（如 1.mp4）：回退用目录名解析，集号保留数字
    if NUMERIC_STEM_RE.match(p.stem):
        parent_stem = p.parent.name
        pt, pc = parse_title(parent_stem, parse_year(parent_stem))
        if pt: title_en = pt
        if pc and not title_cn: title_cn = pc
        if not year: year = parse_year(parent_stem)
        if kind == "episode":
            episode = int(p.stem)
            sm2 = S_RE.search(parent_stem)
            if season is None and sm2: season = int(sm2.group(1))
    item = MediaItem(path=str(p), kind=kind, title_en=title_en, title_cn=title_cn, year=year,
                     season=season, episode=episode, show_name=show_name, show_cn=show_cn,
                     size=st.st_size, added=datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"))
    # .nfo：视频同名优先，其次父目录同名
    for cand in [Path(str(p) + ".nfo"), p.with_suffix(".nfo"), p.parent / f"{p.stem}.nfo"]:
        if cand.is_file():
            d = parse_kodi_nfo(cand)
            if d:
                item.nfo_title = d.get("title", ""); item.nfo_original = d.get("originaltitle", "")
                item.nfo_rating = d.get("rating"); item.nfo_plot = d.get("plot", "")
                item.nfo_imdb = d.get("imdb", "")
                if not year and d.get("year"): item.year = d["year"]
                if d.get("title") and not title_cn and re.search(r"[\u4e00-\u9fff]", d["title"]):
                    item.title_cn = d["title"]
                break
    data = probe(str(p))
    fmt = data.get("format", {})
    try: item.duration_sec = float(fmt.get("duration")) if fmt.get("duration") else None
    except Exception: pass
    if fmt.get("bit_rate"):
        try: item.bitrate = f"{int(fmt['bit_rate']) / 1_000_000:.2f} Mbps"
        except Exception: pass
    for s in data.get("streams", []):
        tags = s.get("tags", {}) or {}
        lang = (tags.get("language") or "").lower()
        if s.get("codec_type") == "video" and not item.video_codec:
            item.video_codec = s.get("codec_name", "")
            item.video_profile = s.get("profile", "")
            if s.get("width") and s.get("height"):
                item.resolution = f"{s['width']}×{s['height']}"
            item.pix_fmt = s.get("pix_fmt", "")
            fr = s.get("avg_frame_rate") or s.get("r_frame_rate") or ""
            try:
                num, den = fr.split("/"); item.fps = f"{int(num)/int(den):.3f}" if int(den) else fr
            except Exception: item.fps = fr
            if any(k in str(s.get("tags", {})).lower() for k in ("hdr10", "dovi", "dolby vision")) or "hdr" in str(s.get("side_data_list", "")).lower():
                sd = (str(s.get("side_data_list", "")) + " " + str(s.get("tags", {}))).lower()
                if "dolby vision" in sd or "dovi" in sd: item.hdr = "Dolby Vision"
                elif "hdr10+" in sd: item.hdr = "HDR10+"
                elif "hdr" in sd: item.hdr = "HDR10"
        elif s.get("codec_type") == "audio":
            item.audio.append({"codec": s.get("codec_name", ""), "profile": s.get("profile", ""),
                               "channels": _channels(s.get("channel_layout", ""), s.get("channels", 0)),
                               "layout": s.get("channel_layout", ""), "language": lang,
                               "bitrate": f"{int(s['bit_rate'])//1000} kbps" if s.get("bit_rate") else ""})
        elif s.get("codec_type") == "subtitle":
            item.embedded_subs.append({"codec": s.get("codec_name", ""), "language": lang,
                                       "title": tags.get("title", "")})
    item.external_subs = find_external_subs(p)
    item.poster = find_poster(p, Path(search_root) if search_root else None)
    return item

def scan_library(roots: dict[str, str], progress=None) -> list[MediaItem]:
    """roots: {'Movies': path, 'TV Shows': path}。递归扫描，跳过隐藏目录。"""
    items: list[MediaItem] = []
    for kind, root in roots.items():
        rp = Path(root)
        if not rp.is_dir(): continue
        for dirpath, dirnames, filenames in os.walk(rp):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in ("$RECYCLE.BIN",))
            for fn in sorted(filenames):
                if Path(fn).suffix.lower() not in VIDEO_EXTS: continue
                p = Path(dirpath) / fn
                if kind == "movie":
                    items.append(build_item(str(p), "movie", search_root=str(rp)))
                else:
                    # 剧名 = TV Shows 下一级目录；顶层散文件取文件名标题
                    rel = p.relative_to(rp)
                    show = rel.parts[0] if len(rel.parts) > 1 else parse_title(p.stem, parse_year(p.stem))[0]
                    cn = extract_cn(rel.parts[0]) if len(rel.parts) > 1 else None
                    items.append(build_item(str(p), "episode", show_name=show, show_cn=cn, search_root=str(rp)))
                if progress: progress(len(items), str(p))
    return items
