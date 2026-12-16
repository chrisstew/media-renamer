from pathlib import Path

import pytest

from mediarenamer import naming
from mediarenamer.parser import parse

MOVIES = Path("/media/Movies")
TV = Path("/media/TV")


@pytest.mark.parametrize(
    "source, expected",
    [
        ("Dune.2021.2160p.WEB-DL.mkv", "Movies/Dune (2021)/Dune (2021).mkv"),
        ("Dune (2021)/dune.2021.1080p.mkv", "Movies/Dune (2021)/Dune (2021).mkv"),
        ("1917.2019.1080p.BluRay.x264.mkv", "Movies/1917 (2019)/1917 (2019).mkv"),
        (
            "Blade.Runner.1982.Directors.Cut.1080p.mkv",
            "Movies/Blade Runner (1982)/Blade Runner (1982) - Director's Cut.mkv",
        ),
        ("Some.Movie.2005.CD2.avi", "Movies/Some Movie (2005)/Some Movie (2005)-part2.avi"),
        (
            "The.Expanse.S01E01.1080p.BluRay.x264-GRP.mkv",
            "TV/The Expanse/Season 01/The Expanse S01E01.mkv",
        ),
        (
            "The Office (US)/Season 2/03 - Office Olympics.mkv",
            "TV/The Office (US)/Season 02/The Office (US) S02E03 - Office Olympics.mkv",
        ),
        ("Show.Name.S01E01E02.mkv", "TV/Show Name/Season 01/Show Name S01E01-E02.mkv"),
        ("Show.Name.S00E05.Christmas.Special.mkv", "TV/Show Name/Season 00/Show Name S00E05 - Christmas Special.mkv"),
    ],
)
def test_targets(source, expected):
    m = parse(source)
    target = naming.video_target(m, Path(source).suffix, MOVIES, TV)
    assert str(target.relative_to("/media")) == expected


def test_movie_without_year_needs_review():
    assert "no year found" in parse("Some Random Film.mkv").problems


def test_sanitize_removes_illegal_characters():
    assert naming.sanitize('Mission: Impossible? "Yes"') == "Mission - Impossible Yes"


def test_tmdb_id_tag():
    m = parse("Dune.2021.mkv")
    target = naming.video_target(m, ".mkv", MOVIES, TV, tmdb_id=438631)
    assert target == MOVIES / "Dune (2021) [tmdbid-438631]" / "Dune (2021) [tmdbid-438631].mkv"


@pytest.mark.parametrize(
    "tags, suffix",
    [
        (["en"], ".en"),
        (["eng"], ".en"),
        (["English"], ".en"),
        (["en", "forced"], ".en.forced"),
        (["English", "SDH"], ".en.sdh"),
        (["2", "French"], ".fr"),
        ([], ""),
    ],
)
def test_subtitle_suffix(tags, suffix):
    assert naming.subtitle_suffix(tags) == suffix
