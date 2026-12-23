import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import pytest
from nas_media_manager.scanner import (parse_year, parse_title, series_key, parse_kodi_nfo,
                                       find_external_subs, extract_cn, MediaItem)
from nas_media_manager.subtitles import candidate_score, rank_candidates, is_dual_text
from nas_media_manager.db import LibraryDB

def test_parse_year_and_title():
    assert parse_year("Blade Runner (1982) Final Cut 1080p") == 1982
    en, cn = parse_title("Blade Runner (1982) Final Cut 1080p BluRay.x264", 1982)
    assert "Blade Runner" in en
    en, cn = parse_title("[审死官]Justice.My.Foot.1992.BluRay", 1992)
    assert cn == "审死官"

def test_series_key():
    assert series_key("Blade Runner", None, 1982) == series_key("Blade Runner 2049", None, 2017) == "blade runner"
    assert series_key("The Bourne Identity", None, 2002) == series_key("The Bourne Supremacy", None, 2004)

def test_nfo_kodi_xml(tmp_path):
    f = tmp_path / "x.nfo"
    f.write_text('<movie><title>审死官</title><originaltitle>Justice My Foot</originaltitle><rating>7.1</rating><year>1992</year></movie>')
    d = parse_kodi_nfo(f)
    assert d["title"] == "审死官" and d["rating"] == 7.1
    f.write_text("pirate release notes")
    assert parse_kodi_nfo(f) == {}

def test_external_subs_dual(tmp_path):
    v = tmp_path / "Alien.2014.1080p.mkv"; v.write_bytes(b"x")
    (tmp_path / "Alien.2014.1080p.简体&英文.srt").write_text("1")
    (tmp_path / "Other.Show.S01E01.en.srt").write_text("1")
    subs = find_external_subs(v)
    assert len(subs) == 1 and subs[0]["dual"] and subs[0]["label"] == "中英双语"

def test_subtitle_ranking_dual_first():
    cands = [{"lang": "eng", "release_name": "BluRay"}, {"lang": "chi", "release_name": "x"},
             {"lang": "chi", "release_name": "简体&英文"}]
    ranked = rank_candidates(cands)
    assert candidate_score(ranked[0])[0] == 3
    assert is_dual_text("Movie.简体&英文.srt")

def test_db_roundtrip(tmp_path):
    db = LibraryDB(tmp_path / "t.db")
    it = MediaItem(path="/mnt/NAS/Movies/x.mkv", kind="movie", title_en="X", size=123, added="2026-01-01T00:00:00")
    db.put(it)
    assert db.get("/mnt/NAS/Movies/x.mkv", 123, __import__("os").stat("/dev/null").st_mtime) is None  # mtime 不符
