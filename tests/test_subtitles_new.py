import io, sys, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.scanner import MediaItem
from nas_media_manager.zimuku import ZimukuClient, BmpOcr
from nas_media_manager.assrt import lang_from_assrt
from nas_media_manager.archive import extract_best
from nas_media_manager.subtitles import candidate_score, rank_candidates

def _client():
    c = ZimukuClient.__new__(ZimukuClient)
    c.base = "https://zimuku.org"; c.log = lambda *a: None
    return c

MOVIE_HTML = """<html><table><tbody>
<tr><td><img alt="&nbsp;English&nbsp;"></td><td><a href="/detail/1.html">Inception.2010.1080p.BluRay.x264-EN</a></td></tr>
<tr><td><img alt="&nbsp;简体中文字幕&nbsp;English字幕&nbsp;双语字幕"></td><td><a href="/detail/2.html">Inception.2010.1080p.BluRay.x264-CHS-ENG</a></td></tr>
</tbody></table></html>""".encode()

def test_zimuku_first_page_dual_detected():
    it = MediaItem(path="/x/Inception.2010.mkv", kind="movie", title_en="Inception", year=2010)
    cands = _client().parse_first_page(MOVIE_HTML, it)
    assert len(cands) == 2
    assert cands[1]["lang"] == "dual" and candidate_score(cands[1])[0] == 3
    assert rank_candidates(cands)[0]["id"].endswith("/detail/2.html")

SEASON_HTML = """<html><div class="subs box clearfix"><tbody>
<tr><td class="tac lang"><img title="English字幕"></td><td><a href="/d/10.html">Fallout.S01E01.1080p.WEB-DL-EN</a></td></tr>
<tr><td class="tac lang"><img title="简体中文字幕"></td><td><a href="/d/11.html">Fallout.S01E02.1080p.WEB-DL-CHS</a></td></tr>
</tbody></div></html>""".encode()

def test_zimuku_season_page_episode_filter():
    it = MediaItem(path="/x/Fallout.S01E01.mkv", kind="episode", show_name="Fallout", season=1, episode=1)
    cands = _client().parse_season_page(SEASON_HTML, it)
    assert len(cands) == 1 and cands[0]["id"].endswith("/d/10.html")

def test_assrt_lang_mapping():
    assert lang_from_assrt({"lang": {"desc": "双语", "langlist": {"langchi": True, "langeng": True}}}) == "dual"
    assert lang_from_assrt({"lang": {"desc": "简", "langlist": {"langchi": True}}}) == "chi"
    assert lang_from_assrt({"lang": {"desc": "繁", "langlist": {"langcht": True}}}) == "cht"
    assert lang_from_assrt({"lang": {"desc": "英", "langlist": {"langeng": True}}}) == "eng"

def test_extract_best_prefers_dual_srt():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Movie.2010.en.srt", "1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        z.writestr("Movie.2010.简体&英文.srt", "1\n00:00:01,000 --> 00:00:02,000\n你好 Hello\n")
        z.writestr("readme.txt", "not a sub")
    got, ext = extract_best(buf.getvalue(), "Movie.2010.zip")
    assert ext == ".srt" and "你好" in got.decode()

def test_bmp_ocr_rejects_non_bmp():
    import pytest
    with pytest.raises(ValueError):
        BmpOcr("aGVsbG8=")

RATED_HTML = """<html><table><tbody>
<tr><td><i class="rating-star allstar30 tooltips" title="字幕质量:6分"></i></td><td><img alt="&nbsp;简体中文字幕&nbsp;English字幕&nbsp;双语字幕"></td><td><a href="/detail/5.html">Inception.2010.1080p.BluRay.x264-LOW</a></td></tr>
<tr><td><i class="rating-star allstar50 tooltips" title="字幕质量:10分"></i></td><td><img alt="&nbsp;简体中文字幕&nbsp;English字幕&nbsp;双语字幕"></td><td><a href="/detail/6.html">Inception.2010.1080p.BluRay.x264-HIGH</a></td></tr>
</tbody></table></html>""".encode()

def test_zimuku_rating_parsed_and_ranked_first():
    it = MediaItem(path="/x/Inception.2010.1080p.BluRay.x264.mkv", kind="movie", title_en="Inception", year=2010)
    cands = _client().parse_first_page(RATED_HTML, it)
    assert [c["rating"] for c in cands] == [6.0, 10.0]
    assert rank_candidates(cands, it)[0]["id"].endswith("/detail/6.html")
