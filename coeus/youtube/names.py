"""How videos are called on YouTube: the owner's prefix, name, date format and pattern.

Whatever they choose, two videos never end up with the same title: what is missing to tell
them apart (camera, date or part) is added at the end.
"""
from __future__ import annotations

import re
import string
from dataclasses import dataclass, replace
from datetime import date, timedelta

TITLE_MAX = 100  # YouTube's limit
DEFAULT_PATTERN = "{camera} — {date} (part {part}/{parts})"
DEFAULT_DATE = "YYYY-MM-DD"
PLACEHOLDERS = ("prefix", "camera", "date", "part", "parts", "start", "end")
DATE_CHOICES = ("YYYY-MM-DD", "DD-MM-YYYY", "DD/MM/YYYY", "MM/DD/YYYY", "D MMM YYYY",
                "ddd D MMM YYYY", "D MMMM YYYY", "YYYYMMDD")
_DATE = re.compile(r"\[([^\]]*)\]|YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd")
_MONTHS = ("January February March April May June July August September October November "
           "December").split()
_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


@dataclass(frozen=True)
class Style:
    prefix: str = ""
    name: str = ""  # used in place of the camera's name
    date_format: str = DEFAULT_DATE
    pattern: str = DEFAULT_PATTERN


@dataclass(frozen=True)
class Video:
    camera: str
    day: date
    part: int = 1
    parts: int = 1
    start: str = ""
    end: str = ""


def style_of(cam, defaults: dict) -> Style:
    """The camera's own choices, and the general ones where it has none."""
    own = (cam.yt_title_template or "").strip() if cam is not None else ""
    # The pattern every camera had before there was a general one: not a choice of its own.
    own = "" if own == DEFAULT_PATTERN else own

    def pick(field: str, key: str, fallback: str) -> str:
        return ((getattr(cam, field, "") or "").strip() or str(defaults.get(key) or "").strip()
                or fallback)
    return Style(prefix=pick("yt_prefix", "names.prefix", ""),
                 name=(getattr(cam, "yt_name", "") or "").strip(),
                 date_format=pick("yt_date_format", "names.date_format", DEFAULT_DATE),
                 pattern=own or str(defaults.get("names.pattern") or "").strip() or DEFAULT_PATTERN)


def format_date(fmt: str, day: date) -> str:
    """YYYY, YY, MMMM (December), MMM, MM, M, DD, D, dddd (Saturday), ddd; [text] stays."""
    values = {"YYYY": f"{day.year:04d}", "YY": f"{day.year % 100:02d}",
              "MMMM": _MONTHS[day.month - 1], "MMM": _MONTHS[day.month - 1][:3],
              "MM": f"{day.month:02d}", "M": str(day.month), "DD": f"{day.day:02d}",
              "D": str(day.day), "dddd": _DAYS[day.weekday()], "ddd": _DAYS[day.weekday()][:3]}
    return _DATE.sub(lambda m: m[1] if m[1] is not None else values[m[0]], fmt)


def problem(style: Style) -> str:
    """What the owner has to correct before this can be used ("" if nothing)."""
    try:
        fields = [f for _, f, spec, conv in string.Formatter().parse(style.pattern)
                  if f is not None or spec or conv]
    except ValueError:
        return "A { or } in the pattern has no partner."
    for field in fields:
        if field not in PLACEHOLDERS:
            return (f"The pattern has {{{field}}}, which Coeus doesn't know. It knows "
                    + ", ".join(f"{{{p}}}" for p in PLACEHOLDERS) + ".")
    if not _DATE.search(style.date_format):
        return "The date format needs parts such as YYYY, MM and DD."
    if any(c in f"{style.prefix}{style.name}{style.date_format}{style.pattern}" for c in "<>"):
        return "YouTube doesn't allow < and > in a title."
    return ""


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _cut(text: str, limit: int = TITLE_MAX) -> str:
    text = " ".join(text.replace("<", "").replace(">", "").split())
    while _units(text) > limit:
        text = text[:-1]
    return text.strip()


def _render(style: Style, v: Video) -> str:
    values = {"prefix": style.prefix, "camera": style.name or v.camera,
              "date": format_date(style.date_format, v.day), "part": v.part, "parts": v.parts,
              "start": v.start, "end": v.end}
    try:
        text = style.pattern.format(**values)
    except (KeyError, IndexError, ValueError, AttributeError):  # saved by an older version
        text = DEFAULT_PATTERN.format(**values)
    if style.prefix and "{prefix}" not in style.pattern:
        text = f"{style.prefix} {text}"
    return _cut(text)


def title(style: Style, v: Video, others: list[tuple[Style, str]] = ()) -> tuple[str, str]:
    """(the video's title, what was added so that no other video has the same one).

    `others` are the styles and names of the other cameras.
    """
    base, missing = _render(style, v), []
    if any(_render(s, replace(v, camera=name)) == base for s, name in others):
        missing.append(_cut(v.camera, 40))
    if any(_render(style, replace(v, day=v.day + timedelta(days=n))) == base
           for n in (1, 7, 28, 29, 30, 31, 365, 366)):
        missing.append(v.day.isoformat())
    if v.parts > 1 and _render(style, replace(v, part=v.part + 1, start="98:98",
                                              end="99:99")) == base:
        missing.append(f"{v.part}/{v.parts}")
    if not base and not missing:
        missing = [_cut(v.camera, 40), v.day.isoformat()]
    if not missing:
        return base, ""
    extra = " ".join(missing)
    head = _cut(base, TITLE_MAX - _units(extra) - 3)
    return (f"{head} · {extra}" if head else extra), extra


def with_mark(text: str, mark: str) -> str:
    """The title with something short at the end, still within YouTube's limit."""
    return f"{_cut(text, TITLE_MAX - _units(mark) - 1)} {mark}"
