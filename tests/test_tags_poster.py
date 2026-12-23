import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import MediaItem
from nas_media_manager.rottentomatoes import parse_search_page, _big_poster_url
from nas_media_manager.app import build_tags

HTML = '''<search-page-media-row release-year="2010" tomatometer-score="86">
<a href="https://www.rottentomatoes.com/m/inception"><img src="https://resizing.flixster.com/ABC=/fit-in/80x126/v2/https://resizing.flixster.com/DEF=/v3/t/assets/p1.jpg"></a>
<a href="https://www.rottentomatoes.com/m/inception" data-qa="info-name" slot="title">Inception</a></search-page-media-row>'''

def test_rt_poster_parsed_and_upscaled():
    rows = parse_search_page(HTML)
    assert rows[0]["poster"].startswith("https://resizing.flixster.com/ABC=/fit-in/80x126/")
    assert _big_poster_url(rows[0]["poster"]) == "https://resizing.flixster.com/ABC=/fit-in/500x750/v2/https://resizing.flixster.com/DEF=/v3/t/assets/p1.jpg"

def _mk(**kw):
    base = dict(path="/x/Movie.2024.2160p.BluRay.REMUX.HEVC.10bit.TrueHD.7.1.Atmos-WiKi.mkv", kind="movie",
                title_en="Movie", year=2024, resolution="3840×2160", video_codec="hevc",
                pix_fmt="yuv420p10le", hdr="HDR10", duration_sec=7200.0,
                audio=[{"codec": "truehd", "layout": "7.1", "channels": "7.1", "language": "eng", "bitrate": ""}])
    base.update(kw); return MediaItem(**base)

def test_build_tags_4k_atmos():
    tags = build_tags(_mk())
    assert tags[:5] == ["4K", "x265", "10bit", "HDR10", "7.1 TrueHD Atmos"], tags

def test_build_tags_1080p_stereo_aac():
    it = _mk(path="/x/Show.S01E01.1080p.WEBRip.x264-MeGusta.mkv", kind="episode", show_name="Show",
             resolution="1920×1080", video_codec="h264", pix_fmt="yuv420p", hdr="",
             audio=[{"codec": "aac", "layout": "Stereo", "channels": "Stereo", "language": "eng", "bitrate": ""}],
             external_subs=[{"lang": "chi", "label": "中字", "dual": False}])
    tags = build_tags(it)
    assert tags == ["1080p", "x264", "Stereo AAC", "中字"], tags
