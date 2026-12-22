"""The published components and styles of a library, from Figma's REST API.

The Plugin API lists a library's variables, not its components or styles: only the REST
API does, with the designer's token (bridge_comments keeps it; it goes in the request to
Figma and nowhere else). It reads any file the token's account can open, so it needs no
plugin and no open file.

    POST /library  {file: "<link to the library file, or its key>"}
        -> {ok, fileKey, name, sets, components, styles}
        sets:       [{key, name, page, frame, description, variants: [[name, key]]}]
        components: [{key, name, page, frame, description}]
        styles:     [{key, name, type, page, frame, description}]
        `name` is the file's, when it is open with Figaro or Figma says it (`GET
        /v1/files/:key/meta`, the scope file_metadata:read; best effort), else null. A field
        with nothing in it is left out, and every list is empty for a file that publishes
        nothing.

    POST /library/keys  {components?: [key], styles?: [key], files?: [file key]}
        at most KEYS_MAX keys together, and as many files
        -> {ok, components: {key: {file} | {gone: true} | {closed: true}}, styles: {…}, names: {file key: name},
            stopped: null | {why, error, retry_after?}}
        Which file each published key is from, for `figaro libs`: the Plugin API can't say.
        `gone`: Figma has no such published component or style (404). `closed`: it is in a file
        the token's account can't open (403). Every key after a refusal that would meet the rest
        too (`stopped`: the scope, the token, the limit, no answer) is in neither. A request that
        got no answer at all is made once more. `names` has what is known of the files
        found and of `files`, asked about as the `name` above is.

    Errors: 400 a `file` that is no link or key; 403 `needs_token`, `token_rejected`
    (Figma's 401), `needs_scope` or a file the account can't open; 409 Figma has no such
    file; 429 with `retry_after`, in seconds; 502 no answer (`network` when none came
    at all). Never 404: the CLI reads that as a bridge from before this route.
"""
from __future__ import annotations

import asyncio
import re
import time

from aiohttp import web

import bridge
import bridge_comments
import bridge_exec
import figma_links

TIMEOUT = 40           # seconds for one list: a library of thousands of icons is a large answer
NAME_MAX = 200
VARIANT_MAX = 400      # a variant's name holds every property and its value
DESCRIPTION_MAX = 200
LISTS = ("component_sets", "components", "styles")
KEYS_MAX = 40          # keys one request asks about: each is a request to Figma, and they have a limit
KEYS_AT_ONCE = 3       # a burst of six once failed to look Figma's name up
LOOKUP_TIMEOUT = 10    # s for one key, so that a second try still fits
RETRY_AFTER = 0.5      # s before it
KEYS_WITHIN = 45       # s: after it no more keys are asked, so the reply still reaches the CLI
NAME_TIMEOUT = 8       # s for a file's name: the reply is as good without it
ASSETS = ("components", "styles")
ASSET_KEY = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")  # it goes in a REST path

SCOPES = ("library_content:read, library_assets:read, file_metadata:read (a library's name), "
          "file_versions:read (the window checks a token with it), and for comments file_comments:read and "
          "file_comments:write")
NEW_TOKEN = ("Tell the designer to make a new token in Figma (Settings → Security → Generate new token) with "
             f"{SCOPES}, and to put it in the Figaro window's settings (⚙ → Figma token: Remove the old one "
             "first)")


# ─── Figma ────────────────────────────────────────────────────────────────

async def _list(key, what, token):
    """One of a file's three published lists, only the entries that have a key."""
    data = await bridge_comments._call("GET", f"/v1/files/{key}/{what}", token, timeout=TIMEOUT)
    meta = data.get("meta") if isinstance(data, dict) else None
    items = meta.get(what) if isinstance(meta, dict) else None
    if not isinstance(items, list):
        raise bridge_comments.FigmaError(200, "network")
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("key"), str) and i["key"]]


async def published(key, token):
    """{sets, components, styles} a file publishes, trimmed; bridge_comments.FigmaError
    when Figma doesn't give one of them. `key` is a checked file key."""
    sets, components, styles = [await _list(key, what, token) for what in LISTS]
    return join(sets, components, styles)


# ─── the entries ──────────────────────────────────────────────────────────

def _text(value, most):
    return " ".join(str(value or "").split())[:most]


def _frame(item):
    frame = item.get("containing_frame")
    return frame if isinstance(frame, dict) else {}


def _node(data):
    return str(data.get("nodeId") or data.get("node_id") or "")


def _group(frame):
    """(node id, name) of the component set a variant is in, as its containing_frame says;
    None when it says none. Figma's docs call the value a string and don't say of what, and
    name one field as the other's replacement: an object or a string of either is read."""
    for field in ("containingComponentSet", "containingStateGroup"):
        value = frame.get(field)
        if isinstance(value, dict):
            node, name = _node(value), str(value.get("name") or "")
        elif isinstance(value, str):
            node = name = value
        else:
            continue
        if node or name:
            return node, name
    return None


def _entry(item):
    frame = _frame(item)
    out = {"key": item["key"], "name": _text(item.get("name"), NAME_MAX)}
    for field, value, most in (("page", frame.get("pageName"), NAME_MAX), ("frame", frame.get("name"), NAME_MAX),
                               ("description", item.get("description"), DESCRIPTION_MAX)):
        text = _text(value, most)
        if text:
            out[field] = text
    return out


def join(sets, components, styles):
    """Figma's three lists as {sets, components, styles}: a variant, which Figma lists among
    the components, goes under its set."""
    out_sets, by_node, by_name = [], {}, {}
    for item in sets:
        entry = dict(_entry(item), variants=[])
        out_sets.append(entry)
        if item.get("node_id"):
            by_node[str(item["node_id"])] = entry
        by_name.setdefault((_frame(item).get("pageId"), entry["name"]), []).append(entry)
    singles = []
    for item in components:
        frame, name = _frame(item), _text(item.get("name"), VARIANT_MAX)
        group = _group(frame)
        home = None
        if group:
            home = by_node.get(group[0])
            if home is None:  # no node id: the one set of that name on the page
                named = by_name.get((frame.get("pageId"), _text(group[1], NAME_MAX)), [])
                home = named[0] if len(named) == 1 else None
        if home is None and "=" in name:  # the set itself as the frame a variant is in
            home = by_node.get(_node(frame))
        if home is not None:
            home["variants"].append([name, item["key"]])
            continue
        entry = _entry(item)
        if group and group[1] and not figma_links.node_id(group[1]):  # a variant of a set that isn't listed
            entry["name"] = f"{_text(group[1], NAME_MAX)} / {entry['name']}"
        singles.append(entry)
    return {"sets": out_sets, "components": singles,
            "styles": [dict(_entry(s), type=_text(s.get("style_type"), 20)) for s in styles]}


# ─── POST /library ────────────────────────────────────────────────────────

def _key_of(file):
    """The file key `file` names (a link or a key), which may go in a REST path; None otherwise."""
    if not isinstance(file, str):
        return None
    link = figma_links.parse(file)
    key = link.key if link else file
    return key if link or figma_links.FILE_KEY.match(key) else None


def _fail(text, status, **extra):
    return web.json_response(dict({"ok": False, "error": text}, **extra), status=status)


def _wait(seconds):
    if seconds < 120:
        return f"{seconds} s"
    return f"{seconds // 60} min" if seconds < 7200 else f"{seconds // 3600} h"


def _failed(e, key):
    """(status, text, more fields) of a reply when Figma didn't give the lists."""
    scope = e.status in (401, 403) and "scope" in e.said.lower()
    if scope:
        return 403, ("Figma refused: the token Figaro has lacks the scope library_content:read (published "
                     f"components and styles). {NEW_TOKEN}"), {"needs_scope": True}
    if e.status == 401:
        return 403, f"Figma didn't accept the token Figaro has: it may have expired. {NEW_TOKEN}", {
            "token_rejected": True}
    if e.status == 403:
        said = f' Figma says: "{e.said}".' if e.said else ""
        return 403, (f"Figma refused (403) the library {key}: the token's account can't open this file, or the "
                     f"token lacks library_content:read.{said} Check that the account can open the library; if "
                     f"it can: {NEW_TOKEN}"), {}
    if e.status == 404:
        return 409, (f"Figma has no file {key} for this token: check the link (a library is published from its "
                     "main file, not a branch), and that the token's account can open it"), {}
    if e.status == 429:
        after = e.retry_after
        when = f"in {_wait(after)}" if after is not None else "in a minute"
        return 429, f"Figma's limit on library requests is used up: try again {when}", (
            {"retry_after": after} if after is not None else {})
    if e.status == 400:
        return 400, f"Figma refused it: {e.said or 'a bad request, or the library is too large to answer in time'}", {}
    status, text = bridge_comments.FAILS["network" if e.why == "network" else "busy"]
    return status, text, {"network": True} if e.status == 0 else {}


def _open_name(key):
    for _, info in bridge._live_plugins():
        if info.get("fileKey") == key:
            return info.get("name")
    return None


async def _lookup(path, token, timeout, until=None):
    """A GET of one small thing; one that got no answer at all (a name lookup fails now and then)
    is made once more, while there is time."""
    try:
        return await bridge_comments._call("GET", path, token, timeout=timeout)
    except bridge_comments.FigmaError as e:
        if e.status or (until is not None and time.monotonic() > until):
            raise
    await asyncio.sleep(RETRY_AFTER)
    return await bridge_comments._call("GET", path, token, timeout=timeout)


async def _meta_name(key, token, until=None):
    """A file's name from `GET /v1/files/:key/meta` (the scope file_metadata:read), or None."""
    data = await _lookup(f"/v1/files/{key}/meta", token, NAME_TIMEOUT, until)
    file = data.get("file") if isinstance(data, dict) else None
    name = file.get("name") if isinstance(file, dict) else None
    return _text(name, NAME_MAX) or None


async def _names(keys, token, ask=True, until=None):
    """{file key: name} of the open files, else (`ask`) from Figma. Best effort: what it doesn't
    say is left out, and after a refusal the others would meet too it is not asked again. A
    refusal here never marks the token refused."""
    out = {}
    for key in keys:
        name = _open_name(key)
        if not name and ask and (until is None or time.monotonic() < until):
            try:
                name = await _meta_name(key, token, until)
            except bridge_comments.FigmaError as e:
                ask = e.status in (403, 404) and "scope" not in e.said.lower()  # about this file only
        if name:
            out[key] = name
    return out


async def library_handler(request: web.Request) -> web.Response:
    body, error = await bridge_exec._body(request)
    if error:
        return error
    key = _key_of(body.get("file"))
    if not key:
        return _fail("'file' is a link to the library file, or its file key", 400)
    token = bridge_comments.STATE["token"]
    if not token:
        return _fail("no Figma token yet, and only Figma's REST API lists a library. Tell the designer to make "
                     f"one in Figma (Settings → Security → Generate new token) with {SCOPES}, and to add it in "
                     "the Figaro window's settings (⚙ → Figma token) in any file. Meanwhile, take what the file "
                     "already uses (`figaro inspect` prints ids and keys)", 403, needs_token=True)
    t0 = time.time()
    try:
        data = await published(key, token)
    except bridge_comments.FigmaError as e:
        print(f"[figma] the library {key}: {e.why} (HTTP {e.status})")
        status, text, extra = _failed(e, key)
        if extra.get("token_rejected"):  # a missing scope or a closed file leaves the token as it is
            bridge_comments._refused(e, None, None, "read")
        return _fail(text.replace(token, "…"), status, **extra)
    bridge_comments._accepted()
    name = (await _names([key], token)).get(key)
    return web.json_response(dict(data, ok=True, fileKey=key, name=name,
                                  elapsed_ms=int((time.time() - t0) * 1000)))


# ─── POST /library/keys ──────────────────────────────────────────────────

async def _file_of(what, key, token, until):
    data = await _lookup(f"/v1/{what}/{key}", token, LOOKUP_TIMEOUT, until)
    meta = data.get("meta") if isinstance(data, dict) else None
    file_key = meta.get("file_key") if isinstance(meta, dict) else None
    if not isinstance(file_key, str) or not figma_links.FILE_KEY.match(file_key):
        raise bridge_comments.FigmaError(200, "network")
    return file_key


def _stops(e):
    """(why, text, more fields) of a refusal that the other keys would meet too; None for one
    that is about this key alone."""
    said = e.said.lower()
    if e.status in (401, 403) and "scope" in said:
        return "needs_scope", f"the Figma token lacks the scope library_assets:read. {NEW_TOKEN}", {}
    if e.status == 401 or e.status == 403 and "token" in said:
        return "token_rejected", f"Figma didn't accept the token Figaro has: it may have expired. {NEW_TOKEN}", {}
    if e.status in (400, 403, 404):
        return None
    if e.status == 429:
        after = e.retry_after
        return "limit", "Figma's limit on library requests is used up: run it again " + (
            f"in {_wait(after)}" if after is not None else "in a minute"), (
            {"retry_after": after} if after is not None else {})
    return "network", bridge_comments.FAILS["network" if e.why == "network" else "busy"][1], {}


async def keys_handler(request: web.Request) -> web.Response:
    body, error = await bridge_exec._body(request)
    if error:
        return error
    wanted = []
    for what in ASSETS:
        keys = body.get(what, [])
        if not isinstance(keys, list) or not all(isinstance(k, str) and ASSET_KEY.match(k) for k in keys):
            return _fail(f"'{what}' is a list of published keys", 400)
        wanted += [(what, k) for k in keys]
    if len(wanted) > KEYS_MAX:
        return _fail(f"at most {KEYS_MAX} keys a request", 400)
    named = body.get("files", [])  # files the caller has no name for
    if not isinstance(named, list) or len(named) > KEYS_MAX or not all(
            isinstance(k, str) and figma_links.FILE_KEY.match(k) for k in named):
        return _fail(f"'files' is a list of at most {KEYS_MAX} file keys", 400)
    token = bridge_comments.STATE["token"]
    if not token:
        return _fail("no Figma token yet", 403, needs_token=True)
    found = {what: {} for what in ASSETS}
    stopped, until = [], time.monotonic() + KEYS_WITHIN
    free = asyncio.Semaphore(KEYS_AT_ONCE)

    async def ask(what, key):
        async with free:
            if stopped or time.monotonic() > until:
                return
            try:
                found[what][key] = {"file": await _file_of(what, key, token, until)}
            except bridge_comments.FigmaError as e:
                if e.status == 404:
                    found[what][key] = {"gone": True}
                    return
                stop = _stops(e)
                if not stop and e.status == 403:
                    found[what][key] = {"closed": True}
                if stop and not stopped:
                    why, text, extra = stop
                    print(f"[figma] library keys: {e.why} (HTTP {e.status})")
                    stopped.append(dict(extra, why=why, error=text.replace(token, "…")))
                    if e.status == 401:
                        bridge_comments._refused(e, None, None, "read")
                return
            bridge_comments._accepted()

    if wanted:
        await ask(*wanted[0])  # alone: a refusal of the token or the scope spends one request, not four
        await asyncio.gather(*[ask(*pair) for pair in wanted[1:]])
    files = {a["file"] for answers in found.values() for a in answers.values() if "file" in a}
    refused = bool(stopped) and stopped[0]["why"] != "needs_scope"  # that one is library_assets:read's
    names = await _names(sorted(files.union(named)), token, ask=not refused, until=until)
    return web.json_response(dict(found, ok=True, names=names, stopped=stopped[0] if stopped else None))


def install(app: web.Application):
    app.router.add_post("/library", library_handler)
    app.router.add_post("/library/keys", keys_handler)
