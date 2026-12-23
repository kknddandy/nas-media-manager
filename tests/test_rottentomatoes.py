import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager.rottentomatoes import parse_search_page, RottenTomatoesClient
from nas_media_manager.scanner import MediaItem

MOVIE_HTML = '''<search-page-media-row release-year="2010" tomatometer-score="86" tomatometer-sentiment="POSITIVE">
<a href="https://www.rottentomatoes.com/m/inception" data-qa="info-name" slot="title">Inception</a></search-page-media-row>
<search-page-media-row release-year="2026" tomatometer-score="42">
<a href="https://www.rottentomatoes.com/m/inception_2026" data-qa="info-name" slot="title">Inception</a></search-page-media-row>'''

def test_parse_movie_rows_and_year_pick():
    rows = parse_search_page(MOVIE_HTML)
    assert rows[0] == {"title": "Inception", "year": 2010, "score": 86,
                       "url": "https://www.rottentomatoes.com/m/inception", "poster": ""}
    client = RottenTomatoesClient.__new__(RottenTomatoesClient)
    client.s = None  # 只测选择逻辑：monkeypatch search
    it = MediaItem(path="/x/Inception.2010.mkv", kind="movie", title_en="Inception", year=2010)
    # 模拟 search 返回解析结果，验证 enrich 取年份匹配项
    client.search = lambda item: parse_search_page(MOVIE_HTML)
    client.enrich(it)
    assert it.rt_score == 86 and it.rt_url.endswith("/m/inception")

TV_HTML = '''<search-page-media-row startyear="2024" tomatometerscore="94" tomatometersentiment="POSITIVE">
<a href="https://www.rottentomatoes.com/tv/fallout" data-qa="info-name" slot="title">Fallout</a></search-page-media-row>'''

def test_parse_tv_rows():
    rows = parse_search_page(TV_HTML)
    assert rows[0]["year"] == 2024 and rows[0]["score"] == 94
    assert rows[0]["url"].endswith("/tv/fallout")
