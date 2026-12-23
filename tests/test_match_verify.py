import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import MediaItem
from nas_media_manager.match import extract_signature, candidate_match_score
from nas_media_manager.verify import parse_cues, best_offset, shift_subtitle, verify_subtitle

def _item(**kw):
    base = dict(path="/mnt/NAS/Movies/Inception.2010.1080p.BluRay.x265.10bit.TrueHD.7.1.Atmos-WiKi.mkv",
                kind="movie", title_en="Inception", year=2010, resolution="1920×1080",
                video_codec="hevc", duration_sec=8880.0)
    base.update(kw); return MediaItem(**base)

def test_signature_from_filename_and_probe():
    sig = extract_signature(_item())
    assert sig.sources == {"bluray"} and sig.resolutions == {"1080p"} and sig.codecs == {"x265"}
    assert sig.audios >= {"truehd", "atmos"} and sig.group == "WiKi" and sig.bits == {"10bit"}

def test_match_score_prefers_same_release():
    sig = extract_signature(_item())
    exact = {"title": "Inception.2010.1080p.BluRay.x265.10bit.TrueHD.7.1.Atmos-WiKi"}
    wrong = {"title": "Inception.2010.720p.WEBRip.x264-OtherGroup"}
    assert candidate_match_score(exact, sig)[0] > candidate_match_score(wrong, sig)[0]
    assert candidate_match_score(wrong, sig)[0] < 0  # 来源+分辨率+编码冲突

def _srt(cues, path):
    blocks = []
    for i, (s, e, txt) in enumerate(cues, 1):
        def f(t): return f"{int(t//3600):02d}:{int(t%3600//60):02d}:{int(t%60):02d},{int(round(t%1*1000)):03d}"
        blocks.append(f"{i}\n{f(s)} --> {f(e)}\n{txt}")
    Path(path).write_text("\n\n".join(blocks), encoding="utf-8")

def test_parse_and_offset_detection(tmp_path):
    # 字幕实际比语音晚 15 秒：cue 区间应整体落在语音区间之后
    _srt([(s + 15, e + 15, "你好 Hello") for s, e in [(10, 14), (20, 24), (30, 34), (40, 44)]], tmp_path / "x.srt")
    cues = parse_cues(tmp_path / "x.srt")
    speech = [(10, 14), (20, 24), (30, 34), (40, 44)]
    shift, cov, base = best_offset(cues, speech)
    assert shift == -15 and cov > 0.99 and base < 0.1

def test_shift_subtitle(tmp_path):
    p = tmp_path / "x.srt"
    _srt([(10, 14, "Hello"), (20, 24, "World")], p)
    shift_subtitle(p, -15)  # 钳到 0
    cues = parse_cues(p)
    assert cues[0].start == 0.0 and cues[1].start == 5.0

def test_verify_structural_fail_on_too_few(tmp_path):
    p = tmp_path / "x.srt"; _srt([(10, 14, "Hello")], p)
    res = verify_subtitle("/nonexistent.mkv", p, 100.0, "eng")
    assert res.status == "fail" and res.cues == 1
