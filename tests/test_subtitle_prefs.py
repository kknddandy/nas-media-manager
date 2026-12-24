import io, sys, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import MediaItem
from nas_media_manager.subtitles import SubtitleDownloader, missing_languages, needs_subtitle
from nas_media_manager.archive import extract_best

def _item(subs, **kw):
    base = dict(path="/x/Movie.2010.mkv", kind="movie", title_en="Movie", year=2010, duration_sec=7200.0)
    base.update(kw); return MediaItem(**base, external_subs=subs)

def test_missing_languages_default_zh_dual():
    assert missing_languages(_item([]), ["zh", "dual"]) == {"zh", "dual"}
    assert missing_languages(_item([{"lang": "chs", "dual": False}]), ["zh", "dual"]) == {"dual"}
    assert missing_languages(_item([{"lang": "chs", "dual": True}]), ["zh", "dual"]) == set()
    assert missing_languages(_item([{"lang": "en", "dual": False}]), ["en"]) == set()
    assert missing_languages(_item([{"lang": "en", "dual": False}]), ["zh"]) == {"zh"}
    assert not needs_subtitle(_item([{"lang": "en", "dual": False}]), ["en"])

def test_download_for_skips_when_prefs_satisfied(tmp_path, monkeypatch):
    it = _item([{"lang": "chs", "dual": True}], path=str(tmp_path / "Movie.2010.mkv"))
    dl = SubtitleDownloader(subtitle_languages=["zh", "dual"], verify=False)
    def boom(*a, **k): raise AssertionError("不应搜索")
    monkeypatch.setattr(dl.zimuku, "search", boom)
    assert dl.download_for(it) == "已有符合偏好字幕"

def test_download_for_respects_prefs_filter(tmp_path, monkeypatch):
    # 偏好仅英文：已有中文也不满足，应搜索；只接受英文档位
    it = _item([{"lang": "chs", "dual": False}], path=str(tmp_path / "Movie.2010.mkv"))
    dl = SubtitleDownloader(subtitle_languages=["en"], verify=False)
    monkeypatch.setattr(dl.zimuku, "search", lambda item: [
        {"provider": "zimuku", "id": "x", "title": "中文字幕 Movie 2010", "lang": "chs", "rating": 10},
        {"provider": "zimuku", "id": "y", "title": "Movie 2010 EN", "lang": "eng", "rating": 5},
    ])
    def fake_download(cand, dest):
        assert cand["id"] == "y"  # 中文候选被偏好过滤掉
        dest.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
        return dest
    monkeypatch.setattr(dl.zimuku, "download", fake_download)
    res = dl.download_for(it)
    assert Path(res).name == "Movie.2010.en.srt"

def test_download_saves_extracted_member_real_extension():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Movie.2010.简体&英文.ass", "[ScriptInfo]\nTitle: test\n")
    got, ext = extract_best(buf.getvalue(), "Movie.2010.zip")
    assert ext == ".ass"  # 解压后写真实 .ass 而非 .srt，Kodi 可直接打开
    assert "ScriptInfo" in got.decode()
