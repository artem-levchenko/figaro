"""`figaro ds`: the published components and styles of a library, with their keys.

The bridge reads a library's catalogue with the designer's Figma token (bridge_library,
`POST /library`). This module keeps it on this computer and searches it:
`<state folder>/libraries/<file key>.json` (the state folder is FIGARO_STATE_DIR's, else
~/.cache/figaro; folders 0700, files 0600). A catalogue older than FRESH is read again,
and the kept one still answers when that fails; one not used for KEEP_DAYS goes when
another is saved. It needs no plugin and no open file.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import figma_links

FRESH = 24 * 3600      # s: a kept catalogue younger than this is not read again
KEEP_DAYS = 90         # a file's time is when it was last used, not when it was read
VERSION = 1            # of the file; another one is read anew
TIMEOUT = 150          # s for the bridge: three lists of up to 40 s each
AXIS_VALUES = 12       # values of one axis shown
PAGES_MAX = 20         # pages a summary lists
DESCRIPTION = 100      # characters of a description shown
KEY = re.compile(r"[A-Za-z0-9]{10,}\Z")
TRUE, FALSE = ("true", "yes", "on"), ("false", "no", "off")
KINDS = (("sets", "set"), ("components", "component"), ("styles", "style"))
USE = ("Use a key: await h.importComp(KEY) (a component or a variant) · (await "
       "figma.importComponentSetByKeyAsync(KEY)).defaultVariant (a set) · await figma.importStyleByKeyAsync(KEY)")


def say(text):
    print(text, file=sys.stderr)


# ─── the kept catalogues ─────────────────────────────────────────────────

def folder():
    return Path(os.environ.get("FIGARO_STATE_DIR") or Path.home() / ".cache" / "figaro") / "libraries"


def path_of(key):
    return folder() / f"{key}.json"


def _sound(entry):
    return (isinstance(entry, dict) and isinstance(entry.get("key"), str) and isinstance(entry.get("name"), str)
            and all(isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v)
                    for v in entry.get("variants", []))
            and all(isinstance(entry.get(f, ""), str) for f in ("page", "frame", "description", "type")))


def _complete(data):
    return all(isinstance(data.get(name), list) and all(_sound(e) for e in data[name]) for name, _ in KINDS)


def load(key):
    """The kept catalogue of a library, or None: there is none, or it can't be read."""
    try:
        data = json.loads(path_of(key).read_text(encoding="utf-8"))
        if (data.get("version") == VERSION and data.get("fileKey") == key and isinstance(data.get("name"), str)
                and isinstance(data.get("read"), (int, float)) and _complete(data)):
            return data
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        pass
    return None


def save(catalogue):
    """Keep it, readable only by the user, in one replace."""
    _write(path_of(catalogue["fileKey"]), catalogue)


def _write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        fd = os.open(str(part), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        try:
            os.chmod(part, 0o600)
        except OSError:
            pass
        os.replace(part, path)
    except BaseException:  # a full disk, Ctrl+C: no half a file is left behind
        try:
            part.unlink()
        except OSError:
            pass
        raise
    _sweep()


def _sweep():
    """Remove what nothing has used for KEEP_DAYS, as snapshots.py does with its files."""
    now = time.time()
    for path in list(folder().glob("*")):
        try:
            if now - path.stat().st_mtime > KEEP_DAYS * 86400:
                path.unlink()
        except OSError:
            pass


def _used(key):
    try:
        os.utime(path_of(key))
    except OSError:
        pass


def forget(key):
    try:
        path_of(key).unlink()
    except OSError:
        pass


def kept():
    """The keys of the libraries kept here, broken files included."""
    try:
        return sorted(p.stem for p in folder().glob("*.json") if KEY.match(p.stem))
    except OSError:
        return []


# ─── what Figma said about single keys (`libs`) ──────────────────────────

def keys_path():
    return folder() / "_keys.json"  # no file key starts with "_", so `kept` passes it by


def _kept_about_keys(part, sound):
    try:
        data = json.loads(keys_path().read_text(encoding="utf-8"))
        if data.get("version") == VERSION:
            return {k: a for k, a in data[part].items()
                    if isinstance(a, dict) and isinstance(a.get("at"), (int, float)) and sound(a)}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        pass
    return {}


def key_answers():
    """{"components:<key>" or "styles:<key>": {file, at}, {gone: True, at} or {closed: True, at}}:
    which file a key is from, or that at `at` Figma's REST API had no such published thing, or
    wouldn't show it to the token's account."""
    try:
        os.utime(keys_path())  # it was used: `_sweep` leaves it
    except OSError:
        pass
    return _kept_about_keys("keys", lambda a: a.get("gone") is True or a.get("closed") is True
                            or isinstance(a.get("file"), str))


def file_names():
    """{file key: {name, at}}: what the files of those keys are called."""
    return _kept_about_keys("names", lambda a: isinstance(a.get("name"), str))


def keep_keys(new, names=None):
    _write(keys_path(), {"version": VERSION, "keys": dict(key_answers(), **new),
                         "names": dict(file_names(), **(names or {}))})


# ─── reading ─────────────────────────────────────────────────────────────

def _link_name(link):
    """The library's name as its link writes it: …/design/<key>/UI-Kit → "UI Kit"."""
    if not link:
        return None
    parts = [p for p in urlsplit(link.url).path.split("/") if p]
    if link.key not in parts:
        return None
    rest = parts[parts.index(link.key) + 1:]
    return unquote(rest[0]).replace("-", " ").strip() or None if rest and rest[0] != "branch" else None


def _fetch(cli, key):
    """The bridge's answer to `POST /library`, with `network` when nothing answered it, the
    bridge or Figma."""
    status, resp = cli._request("POST", "/library", {"file": key}, timeout=TIMEOUT)
    if status == 404:  # an older bridge has no such route (this one answers a missing file with 409)
        import cli_extras
        return {"ok": False, "error": "the bridge runs code older than `figaro ds`",
                "hint": "restart it when no other agent is using it:  " + cli_extras.start_hint(restart=True)}
    if status == 0:
        return dict(resp, ok=False, network=True)
    if resp.get("ok") and not _complete(resp):
        return {"ok": False, "error": "the bridge's answer about the library is not complete"}
    return resp


def read(cli, key, link=None, refresh=False, silent=None):
    """(catalogue or None, the bridge's failed answer or None). Both: the kept catalogue, as
    reading it again failed. `silent`: the answer that said nothing answers, which stands for
    this library too, so it is not asked about."""
    old = load(key)
    if old:
        _used(key)
    if old and not refresh and 0 <= time.time() - old["read"] < FRESH:
        return old, None
    resp = silent or _fetch(cli, key)
    if not resp.get("ok"):
        return old, resp
    name = resp.get("name") or _link_name(link) or (old or {}).get("name") or key
    if not any(resp[n] for n, _ in KINDS):
        forget(key)
        branch = " This link is to a branch: give the main file's." if link and "/branch/" in link.url else ""
        return None, {"ok": False, "empty": True,
                      "error": f'"{name}" publishes no components or styles: it is not a published library '
                               f"(Assets → Publish in Figma), or it is a branch, which can't publish.{branch}"}
    catalogue = dict({n: resp[n] for n, _ in KINDS}, version=VERSION, fileKey=key, name=name, read=time.time())
    try:
        save(catalogue)
    except OSError as e:
        say(f"  ⚠ can't keep the library in {folder()}: {e.strerror or e}")
    return catalogue, None


def age(catalogue):
    seconds = max(0, time.time() - catalogue["read"])
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 2 * 86400:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


# ─── searching ───────────────────────────────────────────────────────────

def _props(variant):
    """[(axis, value)] of a variant's name: "Size=L, State=Hover"."""
    return [tuple(p.strip().split("=", 1)) for p in variant.split(",") if "=" in p]


def axes(entry):
    out = {}
    for name, _ in entry.get("variants", []):
        for axis, value in _props(name):
            values = out.setdefault(axis, [])
            if value not in values:
                values.append(value)
    return out


def _points(word, variant):
    """How much a word speaks for a variant: 2 for a whole value, 1 for a part of its name.
    The name of a True/False axis speaks for its True (Yes, On) and against its False."""
    low = variant.casefold()
    props = [(axis.casefold(), value.casefold()) for axis, value in _props(variant)]
    if any(word == value for _, value in props):
        return 2
    if not any(word in value for _, value in props):
        flags = [value for axis, value in props if word in axis and value in TRUE + FALSE]
        if flags:
            return 1 if any(v in TRUE for v in flags) else -1
    return 1 if word in low else 0


def _left_off(words, variant):
    """How many False (No, Off) values a variant has on the axes no word is about."""
    return sum(value.casefold() in FALSE and not any(w in axis.casefold() or w in value.casefold() for w in words)
               for axis, value in _props(variant))


def _variant(entry, words, missing):
    """(name, key) of the variant of a set that has every word of `missing`, the one the words
    speak for most, then with most "Default" values, then with most switched off among the axes
    nobody asked about, then the first listed."""
    best, score = None, None
    for name, key in entry.get("variants", []):
        low = name.casefold()
        if any(w not in low for w in missing):
            continue
        values = [v.casefold() for _, v in _props(name)]
        mine = (sum(_points(w, name) for w in words), values.count("default"), _left_off(words, name))
        if score is None or mine > score:
            best, score = (name, key), mine
    return best


def match(entry, words):
    """(rank, variant or None, whether the words chose the variant) when the entry has every
    word, else None. Rank 0: all in its name; 1: in its name and the variant's; 2: elsewhere."""
    name = entry["name"].casefold()
    text = " ".join(entry.get(f, "") for f in ("name", "page", "frame", "description")).casefold()
    missing = [w for w in words if w not in text]
    variant = _variant(entry, words, missing)
    if missing and variant is None:
        return None
    low = variant[0].casefold() if variant else ""
    rank = 0 if all(w in name for w in words) else 1 if all(w in name or w in low for w in words) else 2
    points = [_points(w, variant[0]) for w in words] if variant else []
    return rank, variant, any(p > 0 for p in points) and not any(p < 0 for p in points)


def search(catalogues, words):
    """Every match, names first."""
    query, found = " ".join(words), []
    for catalogue in catalogues:
        for plural, kind in KINDS:
            for entry in catalogue[plural]:
                got = match(entry, words)
                if got is None:
                    continue
                name = entry["name"].casefold()
                found.append(((got[0], name != query, len(name), name), kind, entry, got[1], got[2], catalogue))
    found.sort(key=lambda f: f[0])
    return [f[1:] for f in found]


def _data(kind, entry, variant, fits, catalogue):
    out = {"kind": kind, "library": catalogue["name"], "fileKey": catalogue["fileKey"]}
    out.update({k: v for k, v in entry.items() if k != "variants"})
    if kind == "set":
        out["axes"] = axes(entry)
        if variant:
            out["variant"] = {"name": variant[0], "key": variant[1], "fits": fits}
    return out


def _lines(kind, entry, variant, fits, library):
    place = " › ".join(dict.fromkeys(p for p in (entry.get("page"), entry.get("frame")) if p))
    head = f'{kind} {entry["type"]}' if kind == "style" and entry.get("type") else kind
    line = f'{head} "{entry["name"]}"' + (f"  ({place})" if place else "") + f'  key {entry["key"]}'
    lines = [line + (f"  [{library}]" if library else "")]
    if kind == "set":
        parts = []
        for axis, values in axes(entry).items():
            more = len(values) - AXIS_VALUES
            parts.append(f"{axis}={'|'.join(values[:AXIS_VALUES])}" + (f"|+{more}" if more > 0 else ""))
        if parts:
            lines.append("    axes: " + "; ".join(parts))
        if variant:
            lines.append(f"    {'fits' if fits else 'variant'}: {variant[0]}  key {variant[1]}")
    note = entry.get("description")
    if note:
        lines.append("    " + (note if len(note) <= DESCRIPTION else note[:DESCRIPTION - 1] + "…"))
    return lines


def _count(n, word, many=None):
    return f"{n} {word if n == 1 else many or word + 's'}"


def summary(catalogue):
    """{library, fileKey, read, sets, components, styles, pages: {page: {sets, …}}, styleTypes}."""
    pages, types = {}, {}
    for plural, _ in KINDS:
        for entry in catalogue[plural]:
            if plural == "styles":
                types[entry.get("type") or "?"] = types.get(entry.get("type") or "?", 0) + 1
                if not entry.get("page"):
                    continue
            here = pages.setdefault(entry.get("page") or "(no page)", {})
            here[plural] = here.get(plural, 0) + 1
    return dict({n: len(catalogue[n]) for n, _ in KINDS}, library=catalogue["name"], fileKey=catalogue["fileKey"],
                read=catalogue["read"], pages=pages, styleTypes=types)


def summary_lines(catalogue):
    s = summary(catalogue)
    words = {"sets": "set", "components": "component", "styles": "style"}
    lines = [f'"{s["library"]}" (key {s["fileKey"]}), read {age(catalogue)}: '
             f'{_count(s["sets"], "component set")}, {_count(s["components"], "single component")}, '
             f'{_count(s["styles"], "style")}']
    pages = list(s["pages"].items())
    for page, counts in pages[:PAGES_MAX]:
        lines.append(f"  page \"{page}\": " + ", ".join(_count(counts[n], w) for n, w in words.items()
                                                     if counts.get(n)))
    if len(pages) > PAGES_MAX:
        lines.append(f"  … and {_count(len(pages) - PAGES_MAX, 'page')} more")
    if s["styleTypes"]:
        lines.append("  styles: " + ", ".join(f"{n} {t}" for t, n in s["styleTypes"].items()))
    return lines


# ─── the command ─────────────────────────────────────────────────────────

def _library_of(word):
    """(key, link) when the word names a library, else (None, None)."""
    link = figma_links.parse(word)
    if link:
        return link.key, link
    if "figma.com/" in word:
        sys.exit(f"figaro: {word} is not a link to a Figma file")
    # A word of 22 letters can be a layer's name (NavigationBarComponent): a key has a digit,
    # or is one kept here.
    if figma_links.FILE_KEY.match(word) and (any(c.isdigit() for c in word) or path_of(word).is_file()):
        return word, None
    return None, None


def _refuse(cli, args, resp):
    if args.json or args.raw:
        return cli._emit(resp, raw=True)
    say(f"figaro: {resp.get('error', 'ds failed')}")
    if resp.get("hint"):
        say(f"   hint: {resp['hint']}")
    return 1


def run(args, cli):
    words = " ".join(args.words or []).split()
    key, link = _library_of(words[0]) if words else (None, None)
    if key:
        words = words[1:]
        catalogue, failed = read(cli, key, link, args.refresh)
        if catalogue is None:
            return _refuse(cli, args, failed)
        catalogues, failures = [catalogue], [(catalogue, failed)] if failed else []
    else:
        catalogues, failures, lost, silent = [], [], None, None
        here = kept()
        for one in here:
            _used(one)  # all are being searched: saving one must not sweep another of them away
        for one in here:
            catalogue, failed = read(cli, one, refresh=args.refresh, silent=silent)
            if failed and failed.get("network"):
                silent = failed
            if catalogue is None:
                lost = failed
                say(f"  ⚠ the library {one} is left out: {failed.get('error')}")
                continue
            catalogues.append(catalogue)
            if failed:
                failures.append((catalogue, failed))
        if not catalogues:
            if lost:
                return _refuse(cli, args, lost)
            return _refuse(cli, args, {"ok": False, "error":
                           'no library is kept on this computer yet: give its link first, as in figaro ds '
                           '"<link to the library file>" button (open that file in Figma → Share → Copy link)'})
    warnings = [f'couldn\'t read "{c["name"]}" again ({f.get("error")}); this is what was read {age(c)}'
                + (f'; {f["hint"]}' if f.get("hint") else "") for c, f in failures]
    for warning in warnings:
        say(f"  ⚠ {warning}")
    query = [w.casefold() for w in words]
    if not query:
        if args.json or args.raw:
            return cli._emit({"ok": True, "libraries": [summary(c) for c in catalogues], "warnings": warnings},
                             raw=True)
        for catalogue in catalogues:
            print("\n".join(summary_lines(catalogue)))
        print('Search: figaro ds ' + (f'"{link.url if link else key}" ' if key else "") + "<words>")
        return 0
    found = search(catalogues, query)
    shown = found[:args.limit]
    if args.json or args.raw:
        return cli._emit({"ok": True, "words": words, "total": len(found),
                          "matches": [_data(*f) for f in shown], "warnings": warnings}, raw=True)
    where = (f'"{catalogues[0]["name"]}" (read {age(catalogues[0])})' if len(catalogues) == 1
             else f"{len(catalogues)} libraries")
    if not found:
        print(f'nothing in {where} matches "{" ".join(words)}": try one word, or without words to see '
              "the pages")
        return 0
    print(f'{_count(len(found), "match", "matches")} in {where}'
          + (f", the first {len(shown)}" if len(shown) < len(found) else "") + ":")
    for kind, entry, variant, fits, catalogue in shown:
        print("\n".join(_lines(kind, entry, variant, fits, catalogue["name"] if len(catalogues) > 1 else None)))
    if len(shown) < len(found):
        print(f"{len(found) - len(shown)} more: add a word, or --limit {len(found)}")
    print(USE)
    return 0
