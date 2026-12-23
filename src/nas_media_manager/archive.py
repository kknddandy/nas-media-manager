"""字幕压缩包解包：zip/tar/gz 原生；rar 走系统 unrar；7z 无工具时跳过。

从压缩包里挑最优成员：双语 > 简体中文 > 繁体中文 > 英文；.srt/.ass 优先，.sup/.txt 垫底。
"""
from __future__ import annotations
import io, shutil, subprocess, tarfile, tempfile, zipfile
from pathlib import Path

SUB_EXTS = (".srt", ".ass", ".ssa", ".sub", ".smi", ".vtt")

def _score_member(name: str) -> tuple[int, int]:
    low = name.lower()
    try: decoded = name.encode("cp437").decode("gbk", "ignore").lower()
    except Exception: decoded = low
    if any(w in decoded for w in ("双语", "中英", "简英", "繁英", "简体&英文", "繁体&英文")) or \
       any(w in low for w in ("chs.eng", "chs&eng", "cht.eng", "cht&eng", "zh-en", "dual")):
        lang = 4
    elif any(w in decoded for w in ("简体", "简中", "简英")) or "chs" in low or ".gb." in low:
        lang = 3
    elif any(w in decoded for w in ("繁体", "繁中", "繁英")) or "cht" in low or ".big5." in low:
        lang = 2
    elif any(w in low for w in ("eng", ".en.", "_en")):
        lang = 1
    else:
        lang = 0
    ext = 0 if low.endswith(".sup") else (1 if low.endswith(".txt") else 2)
    return (lang, ext)

def _fix_garbled(name: str) -> str:
    try: return name.encode("cp437").decode("gbk")
    except Exception: return name

def extract_best(data: bytes, filename: str = "") -> tuple[bytes, str] | None:
    """返回 (字幕字节, 扩展名如 .srt)，解不出返回 None。"""
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if not n.split("/")[-1].startswith(".") and n.lower().endswith(SUB_EXTS + (".sup", ".txt"))]
            if not names: return None
            best = max(names, key=_score_member)
            return z.read(best), Path(_fix_garbled(best)).suffix.lower()
    if tarfile.is_tarfile(io.BytesIO(data)):
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            names = [m.name for m in t.getmembers() if m.isfile() and m.name.lower().endswith(SUB_EXTS + (".sup", ".txt"))]
            if not names: return None
            best = max(names, key=_score_member)
            f = t.extractfile(best)
            if f is None: return None
            return f.read(), Path(best).suffix.lower()
    if filename.lower().endswith((".rar", ".cbr")) and shutil.which("unrar"):
        with tempfile.TemporaryDirectory() as td:
            arc = Path(td) / (filename or "sub.rar"); arc.write_bytes(data)
            r = subprocess.run(["unrar", "x", "-o+", str(arc), td], capture_output=True, timeout=60)
            if r.returncode != 0: return None
            names = [p for p in Path(td).rglob("*") if p.is_file() and p.suffix.lower() in SUB_EXTS + (".sup", ".txt")]
            if not names: return None
            best = max(names, key=lambda p: _score_member(str(p)))
            return best.read_bytes(), best.suffix.lower()
    return None
