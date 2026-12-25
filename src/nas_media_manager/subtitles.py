"""字幕下载编排：zimuku.org + assrt.net（2.assrt.net）。

优先级：中英双语 > 中文 > 英文。已存在双语/中文时跳过；下载保存到视频所在目录
（.zh.srt / .en.srt / .简体&英文.srt / .繁体&英文.srt），供 Kodi 直接识别。
"""
from __future__ import annotations
import os, re, threading
from pathlib import Path
from .assrt import AssrtClient
from .match import candidate_match_score, extract_signature
from .scanner import MediaItem
from .verify import verify_and_adjust
from .zimuku import ZimukuClient, get_shared_client, register_log, unregister_log

DUAL_RE = re.compile(r"(简体|繁体|中英|双语|chs?\s*[+&、]\s*eng?|eng?\s*[+&、]\s*chs?|chinese\s*&\s*english|dual)", re.I)
_VERIFY_SEM = threading.BoundedSemaphore(1)  # ffmpeg silencedetect 串行，避免全片扫描并发打满 CPU 冻 UI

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

def rank_candidates(candidates: list[dict], item: MediaItem | None = None) -> list[dict]:
    """语言档位（双语>中文>英文）→ 字幕质量分（0–10，评价最优优先）→ 制作信息匹配分。"""
    sig = extract_signature(item) if item is not None else None
    def key(c):
        tier = candidate_score(c)[0]
        return (tier, float(c.get("rating") or 0),
                candidate_match_score(c, sig)[0] if sig is not None else 0)
    return sorted(candidates, key=key, reverse=True)

_ZH_LANGS = ("zh", "chs", "cht", "chi", "cn")
_EN_LANGS = ("en", "eng", "english")
_TIER_OF = {"dual": 3, "zh": 2, "en": 1}

def missing_languages(item: MediaItem, prefs) -> set[str]:
    """偏好语言中尚未满足的集合（双语可同时满足中文与英文）。"""
    prefs = set(prefs or ["zh", "dual"])
    subs = item.external_subs or []
    has_dual = any(s.get("dual") for s in subs)
    has_zh = has_dual or any(s.get("lang") in _ZH_LANGS for s in subs)
    has_en = has_dual or any(s.get("lang") in _EN_LANGS for s in subs)
    missing = set()
    if "zh" in prefs and not has_zh: missing.add("zh")
    if "en" in prefs and not has_en: missing.add("en")
    if "dual" in prefs and not has_dual: missing.add("dual")
    return missing

def needs_subtitle(item: MediaItem, prefs) -> bool:
    return bool(missing_languages(item, prefs))

class SubtitleDownloader:
    def __init__(self, assrt_token: str = "", zimuku_cookie_file: str | None = None,
                 log=print, verify: bool = True, auto_shift: bool = True, ai_fallback: bool = True,
                 ai_port: int = 8099, ai_model: str = "muse-glimmer-1.5-30b", subtitle_languages=None):
        self.log = log
        self.verify_enabled, self.auto_shift = verify, auto_shift
        self.prefs = set(subtitle_languages) if subtitle_languages else {"zh", "dual"}
        register_log(log)  # 共享单例的日志经 sink 分发，worker 结束时 close() 注销
        self.zimuku = get_shared_client(cookie_file=zimuku_cookie_file or os.path.expanduser("~/.cache/nas-media-manager/zimuku_cookies.txt"), ai_fallback=ai_fallback, ai_port=ai_port, ai_model=ai_model)
        self.assrt = AssrtClient(assrt_token, log=log)

    def close(self):
        unregister_log(self.log)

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
        missing = missing_languages(item, self.prefs)
        if not missing: return "已有符合偏好字幕"
        desired_tiers = {_TIER_OF[k] for k in self.prefs if k in _TIER_OF}
        candidates: list[dict] = []
        try: candidates += self.zimuku.search(item)
        except Exception as e: self.log(f"zimuku 搜索失败: {e}")
        if self.assrt.configured:
            try: candidates += self.assrt.search(item)
            except Exception as e: self.log(f"assrt 搜索失败: {e}")
        else:
            self.log("assrt 未配置 token（设置页填写），仅使用 zimuku")
        for cand in rank_candidates(candidates, item):
            if candidate_score(cand)[0] not in desired_tiers: continue  # 只下偏好语言
            dest = self._dest_name(video, cand)
            if dest.exists(): return f"已存在: {dest.name}"
            try:
                saved = (self.zimuku.download if cand["provider"] == "zimuku" else self.assrt.download)(cand, dest)
                self.log(f"  ✓ {video.name} → {saved.name} [{cand['provider']}] 评分 {cand.get('rating', 0):g}/10 {cand.get('title','')[:60]}")
                if self.verify_enabled:
                    try:
                        with _VERIFY_SEM:
                            res = verify_and_adjust(item.path, saved, item.duration_sec, cand.get("lang", ""), auto_shift=self.auto_shift)
                        mark = {"pass": "✓ 同步验证通过", "warn": "⚠ 同步验证存疑", "fail": "✗ 同步验证失败"}.get(res.status, "验证未知")
                        self.log(f"    验证: {mark}（{res.cues} 条，偏移 {res.offset:+.0f}s，重叠率 {res.coverage:.0%}）" + (" — 已自动校准" if res.adjusted else ""))
                        for note in res.notes: self.log(f"      · {note}")
                        if res.status == "fail":
                            self.log("    验证失败，删除该文件并尝试下一个候选…")
                            try: saved.unlink()
                            except OSError: pass
                            continue
                    except Exception as e:
                        self.log(f"    验证异常（保留文件）: {e}")
                return str(saved)
            except Exception as e:
                self.log(f"  ✗ {cand.get('provider')} 下载失败: {e}，尝试下一个候选")
        return "未找到合适字幕（双语/中文/英文）"
