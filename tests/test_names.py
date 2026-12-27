"""Video titles: the owner's choices, and never the same title twice."""
from dataclasses import replace
from datetime import date, timedelta
from itertools import product

import pytest

from coeus.models import Camera
from coeus.youtube import names
from coeus.youtube.names import Style, Video

V = Video("Front Door", date(2026, 12, 26), 1, 2, "00:00", "11:50")


@pytest.mark.parametrize("fmt, text", [
    ("YYYY-MM-DD", "2026-12-26"), ("DD/MM/YY", "26/12/26"), ("ddd D MMM YYYY", "Sat 26 Dec 2026"),
    ("dddd, D MMMM", "Saturday, 26 December"), ("[Day] DD.MM.YYYY", "Day 26.12.2026"),
    ("M/D/YYYY", "12/26/2026"), ("YYYYMMDD", "20261226")])
def test_date_formats(fmt, text):
    assert names.format_date(fmt, V.day) == text


def test_the_usual_title_stays_as_it_was():
    assert names.title(Style(), V) == ("Front Door — 2026-12-26 (part 1/2)", "")


def test_prefix_and_name():
    style = Style(prefix="[Home]", name="Porch", date_format="DD MMM YYYY")
    assert names.title(style, V)[0] == "[Home] Porch — 26 Dec 2026 (part 1/2)"
    placed = replace(style, pattern="{date} {prefix} {camera} {part}")
    assert names.title(placed, V)[0] == "26 Dec 2026 [Home] Porch 1"


@pytest.mark.parametrize("pattern, date_format, added", [
    ("{camera}", "YYYY-MM-DD", "2026-12-26 1/2"),
    ("{camera} {date}", "YYYY-MM-DD", "1/2"),
    ("{camera} {date} {start}", "YYYY-MM-DD", ""),
    ("{camera} {date} {part}", "DD MMM", "2026-12-26"),      # the same every year
    ("{camera} {date} {part}", "dddd", "2026-12-26"),        # the same every week
    ("{camera} {date} {part}", "MMMM YYYY", "2026-12-26"),
    ("Recording", "YYYY-MM-DD", "2026-12-26 1/2")])
def test_what_is_missing_is_added_at_the_end(pattern, date_format, added):
    title, extra = names.title(Style(pattern=pattern, date_format=date_format), V)
    assert extra == added and title.endswith(added)


def test_two_cameras_never_share_a_title():
    style = Style(pattern="{date} {part}")
    title, added = names.title(style, V, [(style, "Street")])
    assert added == "Front Door" and title.endswith("Front Door")
    same_name = Style(name="Home")
    assert names.title(same_name, V, [(same_name, "Street")])[1] == "Front Door"


def test_no_two_videos_alike_whatever_the_pattern():
    cams = ["Front Door", "Street", "A very long camera name " * 5]
    days = [date(2026, 1, 1) + timedelta(days=n) for n in (0, 1, 7, 31, 365, 366)]
    for pattern, fmt in product(["{camera}", "x", "{prefix}", "{date}", "{part}", "y" * 200,
                                 "{camera} " + "z" * 120 + " {date} {part}"],
                                ["YYYY-MM-DD", "ddd", "MMM", "DD"]):
        style = Style(pattern=pattern, date_format=fmt, prefix="P")
        seen = [names.title(style, Video(c, d, p, 3, f"0{p}:00", f"0{p}:50"),
                            [(style, o) for o in cams if o != c])[0]
                for c, d, p in product(cams, days, (1, 2, 3))]
        assert len(set(seen)) == len(seen), (pattern, fmt)
        assert all(0 < len(t.encode("utf-16-le")) // 2 <= 100 for t in seen)


def test_youtubes_rules():
    title, _ = names.title(Style(pattern="<b>{camera}</b>\n{date} {part}"), V)
    assert title == "bFront Door/b 2026-12-26 1"
    assert len(names.title(Style(prefix="📷" * 60), V)[0].encode("utf-16-le")) // 2 <= 100
    assert "<" in names.problem(Style(prefix="<"))
    assert "{oops}" in names.problem(Style(pattern="{oops}"))
    assert "partner" in names.problem(Style(pattern="{camera"))
    assert names.problem(Style(pattern="{camera.__class__}")) and names.problem(Style(pattern="{}"))
    assert names.problem(Style(date_format="soon"))
    assert names.problem(Style()) == ""


def test_a_camera_follows_the_general_choice_unless_it_has_its_own():
    general = {"names.prefix": "Home", "names.date_format": "DD-MM-YYYY", "names.pattern": "{camera} {date}"}
    old = Camera(name="A", yt_title_template=names.DEFAULT_PATTERN)  # what every camera used to have
    assert names.style_of(old, general) == Style("Home", "", "DD-MM-YYYY", "{camera} {date}")
    own = Camera(name="A", yt_title_template="{date}!", yt_prefix="X", yt_date_format="YYYY")
    assert names.style_of(own, general) == Style("X", "", "YYYY", "{date}!")
