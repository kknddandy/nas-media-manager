import subprocess, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager import verify as V
from nas_media_manager.verify import Cue, sample_windows, best_offset_windows, _run_silencedetect, verify_subtitle


def test_sample_windows_positions():
    ws = sample_windows(7200)
    assert ws == [(1440, 1560), (3600, 3720), (5760, 5880)], ws
    assert sample_windows(200) == []          # 过短走整片
    short = sample_windows(300)               # 互不重叠
    assert short and all(short[i][1] <= short[i + 1][0] for i in range(len(short) - 1)), short


def test_best_offset_windows_finds_shift():
    # 语音在 1000-1010，字幕写在 980-990（整体偏早 20s）
    windows = [([Cue(980, 990)], [(1000.0, 1010.0)])]
    shift, cov, base = best_offset_windows(windows)
    assert shift == 20.0 and cov == 1.0 and base == 0.0, (shift, cov, base)


def test_run_silencedetect_uses_input_seek():
    seen = {}
    class Resp:
        stderr = "silence_start: 10.0\nsilence_end: 12.0\n"
    def fake_run(cmd, **kw):
        seen["cmd"] = cmd; return Resp()
    with patch.object(subprocess, "run", fake_run):
        silences = _run_silencedetect("/x/video.mkv", start=3600, length=120)
    cmd = seen["cmd"]
    assert cmd.index("-ss") < cmd.index("-i"), cmd  # 输入端 seek 才快
    assert cmd[cmd.index("-ss") + 1] == "3600.00" and cmd[cmd.index("-t") + 1] == "120.00"
    assert silences == [[10.0, 12.0]]


def test_verify_subtitle_sampled_detects_offset(tmp_path):
    # 窗口 (900,1250)：不规则语音间隔（避免周期性造成多个等价偏移）；字幕整体偏早 30s
    speech, t = [], 900
    for gap in [5, 7, 6, 8, 5, 9, 6, 7, 5, 8, 6, 7, 5, 9, 6, 8, 5, 7, 6, 8, 5, 7, 6, 9, 7]:
        speech.append((t, t + 4)); t += 4 + gap
    def fmt(t):
        return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d},000"
    lines = []
    for i, (a, b) in enumerate(speech):
        lines += [str(i + 1), f"{fmt(a - 30)} --> {fmt(b - 30)}", "你好世界"]
    sub = tmp_path / "test.srt"; sub.write_text("\n".join(lines), encoding="utf-8")
    with patch.object(V, "sampled_speech", return_value=[(900, 1250, speech)]):
        res = verify_subtitle("/x/video.mkv", sub, duration=7200, lang="chi")
    assert res.offset == 30.0 and res.coverage == 1.0, res
    assert res.status == "warn"  # 可自动校准
