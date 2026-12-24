"""下载后字幕同步验证：结构检查 + 语音活动对齐。

方法（无 ASR 依赖）：
1. 解析 SRT/ASS 的时间轴：条数、首条/末条位置、密度、语言内容。
2. 用 ffmpeg `silencedetect` 测出音频的语音区间（非静默段）。
3. 计算字幕区间与语音区间的重叠率（coverage），并在 -90s..+90s 内搜索
   使重叠率最大的偏移。偏移接近 0 且重叠率达标 → 同步；偏移大且置信度高
   （best-baseline ≥ 0.12 且 best ≥ 0.5）→ 可自动校准（改写时间轴后复查结构）。
"""
from __future__ import annotations
import os, re, subprocess
from dataclasses import dataclass, field
from pathlib import Path

SRT_TIME = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
ASS_TIME = re.compile(r"^Dialogue:\s*[^,]*,(\d+):(\d{2}):(\d{2})\.(\d{2}),(\d+):(\d{2}):(\d{2})\.(\d{2}),")

@dataclass
class Cue: start: float; end: float; text: str = ""

@dataclass
class VerifyResult:
    status: str = "unknown"          # pass | warn | fail
    offset: float = 0.0              # 最佳偏移（秒，正=字幕需后移）
    coverage: float = 0.0            # 偏移校准后的重叠率
    baseline_coverage: float = 0.0   # 偏移 0 时的重叠率
    cues: int = 0
    first: float | None = None
    last: float | None = None
    notes: list[str] = field(default_factory=list)
    adjusted: bool = False

def _hms(h, m, s, cs, frac_digits=2):
    frac = int(cs) / (10 ** frac_digits)
    return int(h) * 3600 + int(m) * 60 + int(s) + frac

def parse_cues(path: str | Path) -> list[Cue]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    cues: list[Cue] = []
    if Path(path).suffix.lower() in (".ass", ".ssa"):
        for line in text.splitlines():
            m = ASS_TIME.match(line)
            if m:
                g = m.groups()
                cues.append(Cue(_hms(*g[0:4]), _hms(*g[4:8]), line.split(",", 9)[-1] if line.count(",") >= 9 else ""))
    else:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            m = SRT_TIME.search(line)
            if m:
                g = m.groups()
                body = " ".join(lines[i + 1:i + 4]).strip()
                cues.append(Cue(_hms(g[0], g[1], g[2], g[3], 3), _hms(g[4], g[5], g[6], g[7], 3), body))
    if not cues:  # 后缀与内容不符时（如 .ass 内容存为 .srt），再按 ASS 解析一次
        for line in text.splitlines():
            m = ASS_TIME.match(line)
            if m:
                g = m.groups()
                cues.append(Cue(_hms(*g[0:4]), _hms(*g[4:8]), line.split(",", 9)[-1] if line.count(",") >= 9 else ""))
    return sorted(cues, key=lambda c: c.start)

def speech_intervals(video: str | Path, noise_db: int = -40, min_silence: float = 0.5, timeout: int = 600) -> list[tuple[float, float]]:
    """ffmpeg silencedetect → 语音区间（静默段的补集）。失败返回 []。"""
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(video),
             "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}", "-f", "null", "-"],
            capture_output=True, text=True, timeout=timeout)
    except Exception:
        return []
    silences = []
    for m in re.finditer(r"silence_start:\s*([\d.]+)", r.stderr):
        silences.append([float(m.group(1)), None])
    for m in re.finditer(r"silence_end:\s*([\d.]+)", r.stderr):
        if silences and silences[-1][1] is None: silences[-1][1] = float(m.group(1))
    # 需要总时长：用最后一个 silence_end 之外的 ffprobe 兜底
    if not silences: return [(0.0, float("inf"))]
    intervals, cursor = [], 0.0
    for start, end in silences:
        if start > cursor: intervals.append((cursor, start))
        cursor = end if end is not None else start
    intervals.append((cursor, float("inf")))
    return intervals

def _overlap(cues: list[Cue], speech: list[tuple[float, float]], shift: float) -> float:
    """两指针线性扫描：字幕区间平移 shift 后与语音区间的重叠时长 / 字幕总时长。"""
    if not cues or not speech: return 0.0
    total = sum(max(0.0, c.end - c.start) for c in cues)
    if total <= 0: return 0.0
    hit, j = 0.0, 0
    for c in cues:
        a, b = c.start + shift, c.end + shift
        while j < len(speech) and speech[j][1] <= a: j += 1
        k = j
        while k < len(speech) and speech[k][0] < b:
            hit += max(0.0, min(b, speech[k][1]) - max(a, speech[k][0])); k += 1
    return hit / total

def best_offset(cues: list[Cue], speech: list[tuple[float, float]], max_shift: int = 90, step: float = 1.0) -> tuple[float, float, float]:
    """返回 (最佳偏移, 最佳重叠率, 偏移 0 的重叠率)。"""
    base = _overlap(cues, speech, 0.0)
    if not speech or speech == [(0.0, float("inf"))]: return 0.0, base, base
    best_shift, best_cov = 0.0, base
    s = -float(max_shift)
    while s <= max_shift + 1e-9:
        cov = _overlap(cues, speech, s)
        if cov > best_cov: best_shift, best_cov = s, cov
        s += step
    return best_shift, best_cov, base

def _shift_times(text: str, offset: float) -> str:
    def fmt_srt(h, m, s, ms):
        # 先把总毫秒四舍五入再拆分，避免 t%1*1000 四舍五入到 1000 生成 ",1000" 非法时间
        t_ms = max(0, round((h * 3600 + m * 60 + s + ms / 1000.0 + offset) * 1000))
        return f"{t_ms // 3600000:02d}:{t_ms % 3600000 // 60000:02d}:{t_ms % 60000 // 1000:02d},{t_ms % 1000:03d}"
    def fmt_ass(h, m, s, cs):
        t_cs = max(0, round((h * 3600 + m * 60 + s + cs / 100.0 + offset) * 100))
        return f"{t_cs // 360000}:{t_cs % 360000 // 6000:02d}:{t_cs % 6000 // 100:02d}.{t_cs % 100:02d}"
    def sub_srt(m):
        return f"{fmt_srt(*map(int, m.groups()[0:4]))} --> {fmt_srt(*map(int, m.groups()[4:8]))}"
    def sub_ass(m):
        return f"Dialogue: {m.group(0).split(',', 1)[0].split(':', 1)[1].strip()}, {fmt_ass(*map(int, m.groups()[0:4]))},{fmt_ass(*map(int, m.groups()[4:8]))},"
    text = SRT_TIME.sub(sub_srt, text)
    text = ASS_TIME.sub(sub_ass, text)
    return text

def shift_subtitle(path: str | Path, offset: float):
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")  # 原子写入，中断不损坏字幕
    tmp.write_text(_shift_times(p.read_text(encoding="utf-8", errors="ignore"), offset), encoding="utf-8")
    os.replace(tmp, p)

def verify_subtitle(video: str | Path, sub: str | Path, duration: float | None = None, lang: str = "") -> VerifyResult:
    res = VerifyResult()
    try: cues = parse_cues(sub)
    except Exception as e: res.status, res.notes = "fail", [f"无法解析字幕: {e}"]; return res
    res.cues = len(cues)
    if len(cues) < 20:
        res.status = "fail"; res.notes.append(f"字幕条数过少（{len(cues)}），疑似不完整/错误文件"); return res
    res.first, res.last = cues[0].start, cues[-1].end
    if duration:
        if res.first > 600: res.notes.append(f"首条字幕在 {res.first:.0f}s，疑似错位/错集"); res.status = "warn"
        if res.last is not None and res.last < duration * 0.7: res.notes.append(f"末条字幕在 {res.last:.0f}s，视频 {duration:.0f}s，覆盖不足"); res.status = "warn"
        cpm = len(cues) / max(duration / 60, 1)
        if not (2 <= cpm <= 20): res.notes.append(f"字幕密度 {cpm:.1f}/分钟异常"); res.status = "warn"
    joined = " ".join(c.text for c in cues[:200])
    cjk = sum(1 for ch in joined if "\u4e00" <= ch <= "\u9fff")
    if lang in ("dual", "chi", "cht") and cjk < 10: res.notes.append("声称为中文/双语，但正文几乎无汉字"); res.status = "warn"
    if lang == "eng" and not re.search(r"[A-Za-z]{3,}", joined): res.notes.append("声称为英文，但正文几乎无英文词"); res.status = "warn"
    if res.status != "warn": res.status = "pass"
    speech = speech_intervals(video)
    if speech and speech != [(0.0, float("inf"))]:
        res.baseline_coverage = min(1.0, _overlap(cues, speech, 0.0))
        if res.baseline_coverage >= 0.9:
            # 音频几乎无静默段（音乐/低阈值），偏移搜索无意义
            res.coverage, res.offset = res.baseline_coverage, 0.0
            res.notes.append("音频几乎无静默段，仅做结构检查")
        else:
            res.offset, res.coverage, _ = best_offset(cues, speech)
            res.coverage = min(1.0, res.coverage)
            if abs(res.offset) <= 2 and res.baseline_coverage >= 0.45:
                res.notes.append(f"语音对齐良好（重叠率 {res.baseline_coverage:.0%}）")
            elif abs(res.offset) >= 3 and res.coverage - res.baseline_coverage >= 0.12 and res.coverage >= 0.5:
                res.notes.append(f"检测到偏移 {res.offset:+.0f}s（重叠率 {res.baseline_coverage:.0%}→{res.coverage:.0%}），可自动校准")
                res.status = "warn"
            else:
                res.notes.append(f"语音对齐一般（重叠率 {res.baseline_coverage:.0%}，最佳偏移 {res.offset:+.0f}s）")
                res.status = "warn" if res.status == "pass" else res.status
    else:
        res.notes.append("语音区间检测失败，仅做结构检查")
    return res

def verify_and_adjust(video: str | Path, sub: str | Path, duration: float | None = None,
                      lang: str = "", auto_shift: bool = True) -> VerifyResult:
    """验证；偏移可信且 auto_shift 时改写时间轴并复查结构，返回最终结果。"""
    res = verify_subtitle(video, sub, duration, lang)
    if auto_shift and abs(res.offset) >= 3 and res.coverage - res.baseline_coverage >= 0.12 and res.coverage >= 0.5:
        try:
            original = Path(sub).read_text(encoding="utf-8", errors="ignore")
            shift_subtitle(sub, res.offset)
            if len(parse_cues(sub)) != res.cues:  # 校准后复查结构：条数异常则恢复原文件
                Path(sub).write_text(original, encoding="utf-8")
                res.notes.append("自动校准后解析条数异常，已恢复原文件")
            else:
                res.adjusted = True
                res.notes.append(f"已自动校准 {res.offset:+.0f}s")
                res.status = "pass"
                return res
        except Exception as e:
            res.notes.append(f"自动校准失败: {e}")
    return res
