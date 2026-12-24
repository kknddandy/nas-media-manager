import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import plan_numeric_renames, apply_numeric_renames, build_item

def test_numeric_rename_movie_uses_folder_name(tmp_path):
    d = tmp_path / "狮子王 The Lion King (1994)"
    d.mkdir()
    v = d / "1.mkv"; v.write_bytes(b"x")
    plan = plan_numeric_renames(tmp_path, "movie")
    assert [(o.name, n.name) for o, n, _ in plan] == [("1.mkv", "狮子王 The Lion King (1994).mkv")]
    assert apply_numeric_renames(plan) == 1
    assert (d / "狮子王 The Lion King (1994).mkv").is_file() and not v.exists()

def test_numeric_rename_episode_gets_sxeE(tmp_path):
    d = tmp_path / "Show Name" / "Show.Name.S02"
    d.mkdir(parents=True)
    for i in (1, 2):
        (d / f"{i}.mp4").write_bytes(b"x")
    (d / "1.chs.srt").write_text("srt")
    plan = plan_numeric_renames(tmp_path, "episode")
    names = sorted(n.name for _, n, _ in plan)
    assert names == ["Show.Name.S02E01.mp4", "Show.Name.S02E02.mp4"]
    assert apply_numeric_renames(plan) == 2
    assert (d / "Show.Name.S02E01.chs.srt").is_file()  # 伴随字幕同步改名

def test_numeric_rename_skips_existing_target(tmp_path):
    d = tmp_path / "Movie (2020)"
    d.mkdir()
    (d / "1.mkv").write_bytes(b"x")
    (d / "Movie (2020).mkv").write_bytes(b"y")  # 目标已存在
    assert plan_numeric_renames(tmp_path, "movie") == []

def test_build_item_fallback_parses_folder_name(tmp_path):
    d = tmp_path / "狮子王 The Lion King (1994)"
    d.mkdir()
    v = d / "1.mkv"; v.write_bytes(b"x")
    it = build_item(str(v), "movie")
    assert it.title_en == "狮子王 The Lion King" and it.title_cn == "狮子王" and it.year == 1994
