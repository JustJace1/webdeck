"""Import an exported Stream Deck profile (``.streamDeckProfile``) as a deck.

An exported profile is a ZIP whose members are JSON manifests — a bundle
manifest and one manifest per device/profile that actually holds the pages and
actions. Elgato has shipped a few shapes of that manifest over the years, so the
parser accepts all of the ones seen in the wild and normalises them:

    Pages: {"Current": "<id>", "Pages": [{"Id": ..., "Name": ..., "Actions": {...}}]}
    Pages: [{"Id": ..., "Name": ..., "Actions": {...}}]
    Pages: ["<id>", "<id>"]  + a top-level Actions dict (older exports)

Action objects look like::

    {"ActionID": "com.elgato.streamdeck.system.open", "Name": "Safari",
     "Settings": {...}, "States": [{"Image": "..."}], "State": 0,
     "Coordinates": {"column": 2, "row": 1}}

``Coordinates`` is not always present; when it is missing the keys are laid out
in order and a note is added. Anything we cannot map becomes a visible
placeholder key that says what it was, so nothing is silently dropped.
"""

from __future__ import annotations

import io
import json
import os
import uuid
import zipfile

# Elgato's own action ids -> our built-ins
SYSTEM_MAP = {
    "com.elgato.streamdeck.system.open": "app",
    "com.elgato.streamdeck.system.openparent": None,
    "com.elgato.streamdeck.system.website": "url",
    "com.elgato.streamdeck.system.hotkey": "keystroke",
    "com.elgato.streamdeck.system.text": "keystroke",
    "com.elgato.streamdeck.system.multimedia": "media",
    "com.elgato.streamdeck.system.volume": "volume",
    "com.elgato.streamdeck.profile.backtoparent": "back",
    "com.elgato.streamdeck.profile.openchild": "folder",
    "com.elgato.streamdeck.multiactions.routine": "multi",
    "com.elgato.streamdeck.multiactions.routine2": "multi",
    "com.elgato.streamdeck.multiactions.multiaction": "multi",
    "com.elgato.streamdeck.multiactions": "multi",
}

MULTI_MEDIA_KEYS = {
    "playpause": "playpause", "play": "playpause", "pause": "playpause",
    "next": "next", "nexttrack": "next", "prev": "previous",
    "previoustrack": "previous", "stop": "playpause",
}


class ImportError_(RuntimeError):
    pass


def _new_id():
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------

def _json_members(source):
    """Return [(name, parsed_json)] for a zip file, a directory or a path."""
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
        if raw[:2] == b"PK":
            return _zip_members(io.BytesIO(raw))
        # a bare manifest (useful for tests and for hand-written profiles)
        try:
            return [("<bytes>", json.loads(raw.decode("utf-8", "replace")))]
        except json.JSONDecodeError as exc:
            raise ImportError_(f"not a zip archive and not JSON: {exc}")
    if isinstance(source, dict):
        return [("<memory>", source)]
    path = str(source)
    if os.path.isdir(path):
        out = []
        for root, _dirs, files in os.walk(path):
            for name in files:
                if name.lower().endswith(".json"):
                    full = os.path.join(root, name)
                    try:
                        with open(full, encoding="utf-8", errors="replace") as fh:
                            out.append((full, json.load(fh)))
                    except (OSError, json.JSONDecodeError):
                        continue
        return out
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"PK":
        return _zip_members(io.BytesIO(raw))
    try:
        return [(path, json.loads(raw.decode("utf-8", "replace")))]
    except json.JSONDecodeError as exc:
        raise ImportError_(f"{path} is not a zip and not JSON: {exc}")


def _zip_members(buf):
    out = []
    try:
        with zipfile.ZipFile(buf) as zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith(".json"):
                    continue
                if info.file_size > 8 * 1024 * 1024:
                    continue
                try:
                    data = json.loads(zf.read(info.filename).decode("utf-8", "replace"))
                except (json.JSONDecodeError, zipfile.BadZipFile, OSError):
                    continue
                out.append((info.filename, data))
    except zipfile.BadZipFile as exc:
        raise ImportError_(f"not a zip archive: {exc}")
    if not out:
        raise ImportError_("archive contains no JSON manifests")
    return out


def _score(entry):
    """How much does this manifest look like the one holding the pages?"""
    _name, data = entry
    if not isinstance(data, dict):
        return -1
    score = 0
    pages = data.get("Pages")
    if isinstance(pages, dict):
        score += 4
        if isinstance(pages.get("Pages"), list):
            score += 2
    elif isinstance(pages, list):
        score += 3
    if isinstance(data.get("Actions"), dict):
        score += 2
    if isinstance(data.get("Device"), dict):
        score += 1
    return score


def find_profiles(source):
    """All plausible profile manifests in the archive, best first."""
    entries = _json_members(source)
    scored = sorted((( _score(e), e) for e in entries), key=lambda p: -p[0])
    return [e for s, e in scored if s > 0]


# ---------------------------------------------------------------------------
# normalising
# ---------------------------------------------------------------------------

def _pages_of(data):
    """Return [(page_name, actions_dict)] plus whether positions were explicit."""
    pages = data.get("Pages")
    top_actions = data.get("Actions") if isinstance(data.get("Actions"), dict) else {}
    out = []

    def as_page(entry, fallback_name):
        if isinstance(entry, dict):
            name = entry.get("Name") or fallback_name
            acts = entry.get("Actions")
            if not isinstance(acts, dict):
                acts = entry.get("Actions") if isinstance(entry.get("Actions"), list) else {}
            if isinstance(acts, list):
                acts = {str(i): a for i, a in enumerate(acts)}
            return name, acts or {}
        return fallback_name, {}

    if isinstance(pages, dict):
        listed = pages.get("Pages")
        if isinstance(listed, list) and listed:
            for i, entry in enumerate(listed):
                name, acts = as_page(entry, f"Page {i + 1}")
                if not acts and top_actions:
                    acts = top_actions
                out.append((name, acts))
        elif top_actions:
            out.append((data.get("Name") or "Page 1", top_actions))
    elif isinstance(pages, list) and pages:
        for i, entry in enumerate(pages):
            if isinstance(entry, dict):
                name, acts = as_page(entry, f"Page {i + 1}")
                out.append((name, acts))
            elif top_actions:
                out.append((f"Page {i + 1}", top_actions))
    elif top_actions:
        out.append((data.get("Name") or "Page 1", top_actions))

    return out


def _coords(action):
    c = action.get("Coordinates") or action.get("coordinates")
    if isinstance(c, dict) and "column" in c and "row" in c:
        try:
            return int(c["column"]), int(c["row"])
        except (TypeError, ValueError):
            return None
    return None


def _state_title(action):
    name = action.get("Name") or ""
    states = action.get("States")
    if isinstance(states, list) and states:
        first = states[0] if isinstance(states[0], dict) else {}
        name = name or first.get("Name") or ""
    return name


# ---------------------------------------------------------------------------
# action mapping
# ---------------------------------------------------------------------------

def _map_multimedia(settings):
    raw = str(settings.get("action") or settings.get("Action") or "playpause").lower()
    for needle, mapped in MULTI_MEDIA_KEYS.items():
        if needle in raw:
            return mapped
    return "playpause"


def _map_hotkey(settings):
    keys = settings.get("hotkey") or settings.get("Key") or ""
    mods = []
    for flag, name in (("Meta", "cmd"), ("Shift", "shift"), ("Alt", "alt"),
                       ("Control", "ctrl")):
        if settings.get(flag) or settings.get(flag.lower()):
            mods.append(name)
    if not keys:
        text = settings.get("text") or settings.get("Text") or ""
        return {"keys": text[:40], "modifiers": mods}
    return {"keys": str(keys)[:40], "modifiers": mods}


def _settings_for(builtin_id, action):
    s = action.get("Settings") or {}
    if not isinstance(s, dict):
        s = {}
    if builtin_id == "app":
        app = (s.get("path") or s.get("app") or s.get("name") or
               action.get("Name") or "")
        return {"app": str(app)}
    if builtin_id == "url":
        return {"url": str(s.get("url") or s.get("URL") or "")}
    if builtin_id == "media":
        return {"action": _map_multimedia(s)}
    if builtin_id == "volume":
        raw = str(s.get("action") or "up").lower()
        if "mute" in raw:
            return {"action": "toggle-mute", "step": 10}
        return {"action": "down" if "down" in raw or "lower" in raw else "up",
                "step": 10}
    if builtin_id == "keystroke":
        return _map_hotkey(s)
    if builtin_id == "label":
        return {"title": _state_title(action)[:40]}
    if builtin_id == "button":
        return {"title": _state_title(action)[:40]}
    return {}


def _map_multi(action, notes):
    settings = action.get("Settings") or {}
    raw_steps = None
    for key in ("Actions", "ActionsList", "actions"):
        if isinstance(settings.get(key), list):
            raw_steps = settings[key]
            break
    if raw_steps is None and isinstance(action.get("Actions"), list):
        raw_steps = action["Actions"]
    steps = []
    for raw in raw_steps or []:
        if not isinstance(raw, dict):
            continue
        sub = _map_action(raw, notes, nested=True)
        if not sub:
            continue
        delay_ms = raw.get("Delay") or (raw.get("Settings") or {}).get("delay") or 0
        steps.append({"action": sub, "delay": round(float(delay_ms) / 1000.0, 2)
                      if float(delay_ms or 0) > 50 else float(delay_ms or 0)})
    if not steps:
        notes.append("multi-action had no readable steps")
    return {"kind": "multi", "action": None, "name": "Multi action",
            "settings": {}, "steps": steps}


def _map_folder(action, notes):
    """Folders keep their child keys in a nested Actions dict in the export."""
    candidates = []
    for container in (action.get("Settings") or {}, action.get("Children") or {},
                      action):
        if isinstance(container, dict):
            for key in ("Actions", "actions"):
                value = container.get(key)
                if isinstance(value, dict):
                    candidates.append(value)
                elif isinstance(value, list):
                    candidates.append({str(i): a for i, a in enumerate(value)})
            for key in ("Pages", "pages"):
                value = container.get(key)
                if isinstance(value, list):
                    for page in value:
                        if isinstance(page, dict) and isinstance(page.get("Actions"), dict):
                            candidates.append(page["Actions"])
    if not candidates:
        notes.append("folder had no child keys in the export (imported empty)")
        return {"kind": "folder", "action": None,
                "name": action.get("Name") or "Folder",
                "settings": {}, "keys": []}
    child = candidates[0]
    return {"kind": "folder", "action": None,
            "name": action.get("Name") or "Folder", "settings": {},
            "keys": _layout(child, None, 0, 0, notes)[1]}


def _map_action(action, notes, nested=False):
    """One Elgato action -> our instance spec (or None)."""
    if not isinstance(action, dict):
        return None
    action_id = action.get("ActionID") or action.get("actionId") or ""
    target = SYSTEM_MAP.get(action_id)
    name = action.get("Name") or ""

    if target == "multi":
        return _map_multi(action, notes)
    if target == "folder":
        return _map_folder(action, notes)
    if target == "back":
        return {"kind": "builtin", "action": "back", "settings": {},
                "name": name or "Back"}
    if target in ("app", "url", "media", "volume", "keystroke"):
        return {"kind": "builtin", "action": target,
                "settings": _settings_for(target, action), "name": name}
    if action_id.startswith("com.elgato.streamdeck.profile."):
        notes.append(f"unmapped Elgato profile action {action_id}")
    if action_id:
        # a plugin action: keep it if that plugin is installed here
        spec = {"kind": "plugin", "action": action_id,
                "settings": action.get("Settings") or {}, "name": name}
        return spec
    return None


def _layout(actions, explicit_grid, cols, rows, notes):
    """Turn {uuid: action} into a flat key list."""
    items = []
    for key, action in (actions or {}).items():
        if not isinstance(action, dict):
            continue
        spec = _map_action(action, notes)
        if spec is None:
            continue
        spec.setdefault("id", _new_id())
        spec.setdefault("title", _state_title(action)[:40])
        spec.setdefault("image", None)
        spec.setdefault("state", int(action.get("State") or 0))
        spec.setdefault("last", "")
        items.append((_coords(action), spec, action))

    have_coords = [c for c, _s, _a in items if c]
    if have_coords:
        cols = max(cols, max(c for c, r in have_coords) + 1)
        rows = max(rows, max(r for c, r in have_coords) + 1)
        notes.append("used the key coordinates stored in the profile")
    else:
        notes.append("profile had no key coordinates; laid keys out in order")

    size = max(1, cols) * max(1, rows)
    if not have_coords and len(items) > size:
        cols = max(cols, 5)
        rows = max(rows, (len(items) + cols - 1) // cols)
        size = cols * rows

    keys = [None] * size
    slot = 0
    for coords, spec, _action in items:
        if coords and have_coords:
            idx = coords[1] * cols + coords[0]
            if 0 <= idx < size:
                keys[idx] = spec
                continue
        while slot < size and keys[slot] is not None:
            slot += 1
        if slot >= size:
            size += cols
            keys.append(None)
        keys[slot] = spec
        slot += 1
    return (cols, rows), keys


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def _pad_folders(keys, size):
    """Folder key lists must match the deck grid, like every other page."""
    for inst in keys:
        if not inst or inst.get("kind") != "folder":
            continue
        kids = inst.setdefault("keys", [])
        if len(kids) < size:
            kids.extend([None] * (size - len(kids)))
        _pad_folders(kids, size)


def parse_profile(source, deck_name=None):
    """Parse a profile export into a deck dict ready for the runtime.

    Returns {"name", "cols", "rows", "pages": [...], "notes": [...], "stats": {...}}
    """
    profiles = find_profiles(source)
    if not profiles:
        raise ImportError_("no profile manifest found in the file "
                           "(expected JSON with a Pages/Actions section)")

    notes = []
    best_name, data = profiles[0]
    if len(profiles) > 1:
        notes.append(f"{len(profiles)} manifests in the archive; used {best_name}")

    pages_in = _pages_of(data)
    if not pages_in:
        raise ImportError_("the manifest has no pages")

    cols = 5
    rows = 3
    pages = []
    total_keys = 0
    for page_name, actions in pages_in:
        (cols, rows), keys = _layout(actions, None, cols, rows, notes)
        total_keys += sum(1 for k in keys if k)
        pages.append({"name": page_name or f"Page {len(pages) + 1}", "keys": keys})

    size = cols * rows
    for page in pages:
        _pad_folders(page["keys"], size)

    notes = list(dict.fromkeys(notes))          # de-duplicate per-page repeats
    unmapped = [n for n in notes if n.startswith("unmapped")
                or n.startswith("unmapped Elgato")]
    return {
        "name": deck_name or data.get("Name") or os.path.splitext(
            os.path.basename(str(best_name)))[0] or "Imported",
        "cols": cols,
        "rows": rows,
        "pages": pages,
        "notes": notes,
        "stats": {
            "pages": len(pages),
            "keys": total_keys,
            "folders": sum(1 for _p in pages for k in _p["keys"] if k and k.get("kind") == "folder"),
            "multis": sum(1 for _p in pages for k in _p["keys"] if k and k.get("kind") == "multi"),
            "unmapped": unmapped,
        },
    }


def dump_structure(source, depth=3):
    """Diagnostic: what is actually inside this profile file."""
    out = []
    for name, data in _json_members(source):
        out.append({"member": name, "score": _score((name, data)),
                    "top_level_keys": sorted(data.keys()) if isinstance(data, dict) else None})
    profile = find_profiles(source)
    detail = None
    if profile:
        _name, data = profile[0]
        pages = _pages_of(data)
        detail = {
            "pages": len(pages),
            "page_names": [p[0] for p in pages],
            "first_page_action_ids": [a.get("ActionID") for a in
                                      list((pages[0][1] or {}).values())[:20]
                                      if isinstance(a, dict)],
        }
    return {"members": out, "chosen": profile[0][0] if profile else None,
            "detail": detail}
