"""字幕下载编排：zimuku.org + assrt.net（2.assrt.net）。

优先级：中英双语 > 中文 > 英文。已存在双语/中文时跳过；下载保存到视频所在目录
（.zh.srt / .en.srt / .简体&英文.srt / .繁体&英文.srt），供 Kodi 直接识别。
"""
from __future__ import annotations
import os, re
from pathlib import Path
from .assrt import AssrtClient
from .scanner import MediaItem
from .zimuku import ZimukuClient

DUAL_RE = re.compile(r"(简体|繁体|中英|双语|chs?\s*[+&、]\s*eng?|eng?\s*[+&、]\s*chs?|chinese\s*&\s*english|dual)", re.I)

def is_dual_text(text: str) -> bool: return bool(DUAL_RE.search(text or ""))

def candidate_score(c: dict) -> tuple[int, int]:
    """(优先级, 语言偏好)：双语 3 > 中文 2 > 英文 1 > 其他 0。"""
    text = " ".join(str(c.get(k, "")) for k in ("title", "release_name", "name", "language", "lang"))
    lang = str(c.get("lang") or "").lower()
    if is_dual_text(text) or lang in ("dual", "chs+eng", "chi+eng", "zh+en"):
        return (3, 2)
    if lang in ("chi", "zho", "zh", "chs", "cn") or "chinese" in lang:
        return (2, 2 if "cht" not in lang and "繁" not in text else 1)
    if lang in ("cht",): return (2, 1)
    if lang in ("eng", "en", "english") or "english" in lang:
        return (1, 1)
    return (0, 0)

def rank_candidates(candidates: list[dict]) -> list[dict]:
    return sorted(candidates, key=lambda c: candidate_score(c), reverse=True)

class SubtitleDownloader:
    def __init__(self, assrt_token: str = "", zimuku_cookie_file: str | None = None, log=print):
        self.log = log
        self.zimuku = ZimukuClient(cookie_file=zimuku_cookie_file or os.path.expanduser("~/.cache/nas-media-manager/zimuku_cookies.txt"), log=log)
        self.assrt = AssrtClient(assrt_token, log=log)

    def _dest_name(self, video: Path, cand: dict) -> Path:
        score, _ = candidate_score(cand)
        lang = str(cand.get("lang") or "").lower()
        text = cand.get("title", "") + cand.get("release_name", "")
        if score == 3:
            name = "繁体&英文" if ("繁" in text or lang == "cht") else "简体&英文"
            return video.with_name(f"{video.stem}.{name}.srt")
        if score == 2: return video.with_name(f"{video.stem}.zh.srt")
        if score == 1: return video.with_name(f"{video.stem}.en.srt")
        return video.with_name(f"{video.stem}.{lang or 'und'}.srt")

    def download_for(self, item: MediaItem) -> str:
        video = Path(item.path)
        if any(s.get("dual") for s in item.external_subs): return "已有双语字幕"
        if any(s.get("lang") in ("zh", "chs", "cht", "chi", "cn") for s in item.external_subs): return "已有中文字幕"
        candidates: list[dict] = []
        try: candidates += self.zimuku.search(item)
        except Exception as e: self.log(f"zimuku 搜索失败: {e}")
        if self.assrt.configured:
            try: candidates += self.assrt.search(item)
            except Exception as e: self.log(f"assrt 搜索失败: {e}")
        else:
            self.log("assrt 未配置 token（设置页填写），仅使用 zimuku")
        for cand in rank_candidates(candidates):
            if candidate_score(cand)[0] == 0: continue
            dest = self._dest_name(video, cand)
            if dest.exists(): return f"已存在: {dest.name}"
            try:
                saved = (self.zimuku.download if cand["provider"] == "zimuku" else self.assrt.download)(cand, dest)
                self.log(f"  ✓ {video.name} → {saved.name} [{cand['provider']}] {cand.get('title','')[:60]}")
                return str(saved)
            except Exception as e:
                self.log(f"  ✗ {cand.get('provider')} 下载失败: {e}，尝试下一个候选")
        return "未找到合适字幕（双语/中文/英文）"
