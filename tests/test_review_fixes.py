import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import find_external_subs, MediaItem
from nas_media_manager.verify import _shift_times
from nas_media_manager.match import extract_signature
from nas_media_manager.rottentomatoes import RottenTomatoesClient
import nas_media_manager.app as appmod


def test_external_subs_episode_boundary(tmp_path):
    # S01E01 不应误收 S01E010 / S01E02 的字幕
    (tmp_path / "Show.S01E01.mkv").write_bytes(b"x")
    (tmp_path / "Show.S01E01.chs.srt").write_text("1")
    (tmp_path / "Show.S01E010.chs.srt").write_text("1")
    (tmp_path / "Show.S01E02.eng.srt").write_text("1")
    subs = find_external_subs(tmp_path / "Show.S01E01.mkv")
    names = {Path(s["path"]).name for s in subs}
    assert names == {"Show.S01E01.chs.srt"}, names


def test_external_subs_movie_first_segment(tmp_path):
    # 电影：首段前缀可用（Movie.chs.srt）；但不允许无边界前缀
    (tmp_path / "Movie.2010.mkv").write_bytes(b"x")
    (tmp_path / "Movie.chs.srt").write_text("1")
    (tmp_path / "Movie.2010.chs.srt").write_text("1")
    (tmp_path / "Movie.2010Extra.chs.srt").write_text("1")
    names = {Path(s["path"]).name for s in find_external_subs(tmp_path / "Movie.2010.mkv")}
    assert names == {"Movie.chs.srt", "Movie.2010.chs.srt"}, names


def test_shift_times_rounding_carry():
    # 59.9996s 四舍五入应进位到 00:01:00,000，而不是生成非法 ",1000"
    text = "1\n00:00:59,999 --> 00:01:00,000\nHello\n"
    out = _shift_times(text, 0.0006)
    assert "00:01:00,000" in out and ",1000" not in out, out


def test_signature_numeric_group_ignored():
    it = MediaItem(path="/x/Movie.2010.mkv", kind="movie", title_en="Movie", year=2010)
    assert extract_signature(it).group == ""
    it2 = MediaItem(path="/x/Movie.2010.1080p.BluRay.x264-YTS.mkv", kind="movie", title_en="Movie", year=2010)
    assert extract_signature(it2).group == "YTS"


def test_rt_search_same_year_requires_title_similarity():
    html = '''
    <search-page-media-row release-year="2010" tomatometer-score="86"><a href="https://www.rottentomatoes.com/m/other_movie"><span data-qa="info-name">Other Movie</span></a></search-page-media-row>
    <search-page-media-row release-year="2010" tomatometer-score="92"><a href="https://www.rottentomatoes.com/m/inception"><span data-qa="info-name">Inception</span></a></search-page-media-row>
    '''
    class Resp:
        ok = True; text = html
    c = RottenTomatoesClient(log=lambda m: None)
    c.s.get = lambda *a, **k: Resp()
    it = MediaItem(path="/x/Inception.2010.mkv", kind="movie", title_en="Inception", year=2010)
    rows = c.search(it)
    assert rows[0]["title"] == "Inception" and rows[0]["score"] == 92


def test_save_settings_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "CONFIG_DIR", tmp_path)
    appmod.save_settings({"assrt_token": "secret"})
    import stat
    mode = stat.S_IMODE((tmp_path / "settings.json").stat().st_mode)
    assert mode == 0o600, oct(mode)


def test_is_sidecar_boundary():
    src = Path("/x/Show.S01E01.mkv")
    assert appmod.is_sidecar(src, Path("/x/Show.S01E01.chs.srt"))
    assert appmod.is_sidecar(src, Path("/x/Show.S01E01.nfo"))
    assert not appmod.is_sidecar(src, Path("/x/Show.S01E010.chs.srt"))
    assert not appmod.is_sidecar(src, Path("/x/Show.S01E02.chs.srt"))


def test_build_tags_stereo_audio():
    it = MediaItem(path="/x/Movie.2010.mkv", kind="movie", title_en="Movie",
                   resolution="1920×1080", video_codec="h264",
                   audio=[{"codec": "aac", "channels": "Stereo", "layout": "stereo"}])
    tags = appmod.build_tags(it)
    assert "Stereo AAC" in tags, tags
