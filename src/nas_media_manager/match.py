"""制作信息签名与候选匹配：除片名/年份外，关注来源、分辨率、编码、音轨、HDR、版本、制作组。

候选评分在语言档位（双语>中文>英文）之内比较：同语言档内，来源/编码/分辨率/
制作组/版本越吻合越靠前；来源或分辨率冲突的扣分。ffprobe 探测到的编码/分辨率
与文件名解析的来源/制作组合并成签名。
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from pathlib import Path
from .scanner import MediaItem

# 规范化后只保留一个来源标签
SOURCE_PATTERNS = [
    ("remux", r"\bremux\b"), ("bluray", r"\b(bluray|blu-ray|bdrip|brrip)\b"),
    ("uhd", r"\b(uhd|2160p|4k)\b"), ("web-dl", r"\bweb[- ]?dl\b"),
    ("webrip", r"\bwebrip\b"), ("hdtv", r"\bhdtv\b"), ("dvdrrip", r"\b(dvdrip|dvdr)\b"),
    ("hdrip", r"\bhdrip\b"),
]
RES_PATTERNS = [("2160p", r"\b(2160p|4k|uhd)\b"), ("1080p", r"\b1080p\b"),
                ("720p", r"\b720p\b"), ("480p", r"\b(480p|dvd)\b")]
CODEC_PATTERNS = [("x265", r"\b(x265|hevc|h\.?265)\b"), ("x264", r"\b(x264|avc|h\.?264)\b"),
                  ("av1", r"\bav1\b"), ("vp9", r"\bvp9\b")]
AUDIO_PATTERNS = [("truehd", r"\btruehd\b"), ("dts-hd", r"\bdts[- ]?hd\b"),
                  ("atmos", r"\batmos\b"), ("dd5.1", r"\b(ddp? ?5\.?1|dd ?5\.?1)\b"),
                  ("dd", r"\b(ac3|dd|dolby ?digital)\b"), ("eac3", r"\be[- ]?ac3\b"),
                  ("aac", r"\baac\b")]
HDR_PATTERNS = [("dolby-vision", r"\b(dolby ?vision|\bdv\b)\b"), ("hdr10+", r"\bhdr10\+\b"),
                ("hdr10", r"\bhdr10\b"), ("hdr", r"\bhdr\b")]
EDITION_PATTERNS = [("extended", r"\bextended\b"), ("director's cut", r"\bdirector'?s?\s*cut\b"),
                    ("uncut", r"\buncut\b"), ("final cut", r"\bfinal\s*cut\b"),
                    ("special edition", r"\bspecial\s*edition\b"), ("imax", r"\bimax\b"),
                    ("proper", r"\bproper\b"), ("repack", r"\brepack\b")]
BIT_PATTERNS = [("10bit", r"\b10[- ]?bit\b"), ("8bit", r"\b8[- ]?bit\b")]

@dataclass
class Signature:
    sources: set = field(default_factory=set)
    resolutions: set = field(default_factory=set)
    codecs: set = field(default_factory=set)
    audios: set = field(default_factory=set)
    hdrs: set = field(default_factory=set)
    editions: set = field(default_factory=set)
    bits: set = field(default_factory=set)
    group: str = ""
    year: int | None = None
    season: int | None = None
    episode: int | None = None

    def _match(self, patterns, text):
        return {name for name, pat in patterns if re.search(pat, text, re.I)}

def extract_signature(item: MediaItem) -> Signature:
    name = Path(item.path).name
    sig = Signature(year=item.year, season=item.season, episode=item.episode)
    sig.sources = _match_all(SOURCE_PATTERNS, name)
    sig.resolutions = _match_all(RES_PATTERNS, name)
    # ffprobe 分辨率优先于文件名（按宽度判级：2.39:1 宽银幕 1920×804 属 1080p）
    if item.resolution:
        try:
            w, h = (int(x) for x in item.resolution.split("×"))
            sig.resolutions = {"2160p" if w >= 3840 or h >= 2160 else "1080p" if w >= 1920 or h >= 1080 else "720p" if w >= 1280 or h >= 720 else "480p"}
        except Exception: pass
    sig.codecs = _match_all(CODEC_PATTERNS, name)
    if item.video_codec:
        code = item.video_codec.lower()
        if code in ("hevc",): sig.codecs.add("x265")
        elif code in ("h264", "avc"): sig.codecs.add("x264")
        elif code == "av1": sig.codecs.add("av1")
        elif code == "vp9": sig.codecs.add("vp9")
    sig.audios = _match_all(AUDIO_PATTERNS, name)
    for a in item.audio:
        c = (a.get("codec") or "").lower()
        if c == "truehd": sig.audios.add("truehd")
        elif c == "dts": sig.audios.add("dts-hd")
        elif c in ("eac3", "ec3"): sig.audios.add("eac3")
        elif c == "ac3": sig.audios.add("dd")
        elif c == "aac": sig.audios.add("aac")
    sig.hdrs = _match_all(HDR_PATTERNS, name) | ({"hdr10"} if "HDR" in (item.hdr or "") else set())
    sig.editions = _match_all(EDITION_PATTERNS, name)
    sig.bits = _match_all(BIT_PATTERNS, name)
    m = re.search(r"[-._]([A-Za-z0-9]{2,12})(?:\[[^\]]*\])?$", name.rsplit(".", 1)[0])
    if m and m.group(1).upper() not in ("MKV", "MP4", "TS", "AVI") and not m.group(1).isdigit():
        sig.group = m.group(1)
    return sig

def _match_all(patterns, text):
    return {name for name, pat in patterns if re.search(pat, text, re.I)}

def candidate_match_score(cand: dict, sig: Signature) -> tuple[int, list[str]]:
    """返回 (分数, 命中标签列表)。正分=吻合，负分=冲突。"""
    text = " ".join(str(cand.get(k, "")) for k in ("title", "release_name", "name")).lower()
    score, hits = 0, []
    def check(patterns, sig_set, weight, conflict_weight):
        nonlocal score
        found = _match_all(patterns, text)
        for f in found & sig_set:
            score += weight; hits.append(f)
        for f in found - sig_set:
            # 来源/分辨率/编码冲突扣分；音轨/HDR/版本只加不扣
            if conflict_weight: score -= conflict_weight
    check(SOURCE_PATTERNS, sig.sources, 3, 4)
    check(RES_PATTERNS, sig.resolutions, 2, 3)
    check(CODEC_PATTERNS, sig.codecs, 2, 3)
    check(AUDIO_PATTERNS, sig.audios, 1, 0)
    check(HDR_PATTERNS, sig.hdrs, 1, 0)
    check(EDITION_PATTERNS, sig.editions, 2, 0)
    check(BIT_PATTERNS, sig.bits, 1, 0)
    if sig.group and sig.group.lower() in text:
        score += 4; hits.append(f"group:{sig.group}")
    return score, hits
