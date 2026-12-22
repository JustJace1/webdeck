"""Material Design Icons, by name.

Keys used to draw an emoji. They now draw a glyph from the MDI webfont that ships
in ``static/mdi`` — the same icons a Stream Deck plugin would use — so keys look
like hardware, scale with the key size, and follow the key's colour.

An icon is written as a name, in any of the spellings people type:

    play          mdi-play          mdi:play          MDI:play-circle

Anything that isn't a real MDI name (an emoji, a path, a typo) is left alone and
rendered as text, so old decks keep working and a mistyped name never shows an
invisible box.
"""

import os
import re

CSS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "static", "mdi", "materialdesignicons.min.css")

_NAME_RE = re.compile(r"\.mdi-([a-z0-9-]+)::?before\{content")
_CLEAN_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_names = None


def names():
    """Every icon name the bundled font can draw (cached)."""
    global _names
    if _names is None:
        try:
            with open(CSS_PATH, encoding="utf-8") as fh:
                _names = frozenset(_NAME_RE.findall(fh.read()))
        except OSError:
            _names = frozenset()
    return _names


def normalize(value):
    """Return the bare icon name, or "" when this isn't an MDI icon."""
    if not isinstance(value, str):
        return ""
    name = value.strip().lower()
    for prefix in ("mdi:", "mdi-", "mdi "):
        if name.startswith(prefix):
            name = name[len(prefix):].strip()
            break
    if not name or not _CLEAN_RE.match(name):
        return ""
    return name if name in names() else ""


def is_icon(value):
    return bool(normalize(value))


def css_tag(name):
    """The markup a browser needs for one icon."""
    bare = normalize(name)
    return f'<i class="mdi mdi-{bare}"></i>' if bare else ""
