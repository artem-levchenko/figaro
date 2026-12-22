"""More of the CLI: links, starting the bridge, inspect, shot, link, image, --lib.

figaro.py calls in here for:
- Figma links in place of `-T` and of node ids (figma_links);
- starting the bridge when nothing answers on its port;
- `inspect`, `shot`, `link`, `image`, `exec --shot`, `exec --lib`, `exec --image`;
- `snap`, `diff` and the snapshots `done` keeps (snapshots.py);
- `ds`, a library's published components and styles (catalog.py);
- `libs`, what a file takes from libraries and what it has to publish (library_report.py).

It reaches figaro.py's own functions (`_exec`, `_emit`, `node_expr`)
through `CLI`, which figaro.py sets with attach() — importing it from here
would load a second copy with its own settings.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os
import re
import socket
import sys
import time
from pathlib import Path

import figma_links

# This module loads on every call of the CLI, so what only some commands need is imported
# where it is used: subprocess, tempfile (starting the bridge), http.client (`fetch`; email
# and ssl come with it), the text of `inspect`, `comments` and `notes`, snapshots.py, catalog.py and
# library_report.py.

HERE = Path(__file__).resolve().parent
START = HERE / "start-bridge.sh"
START_PS1 = HERE / "start-bridge.ps1"  # Windows has no bash


def _shots_folder():
    # /tmp/figaro/shots; Windows has no /tmp, so there it is %TEMP%\figaro\shots.
    if os.name != "nt":
        return "/tmp/figaro/shots"
    import tempfile
    return Path(tempfile.gettempdir(), "figaro", "shots")


SHOTS = Path(os.environ.get("FIGARO_SHOTS") or _shots_folder())
TILE = 1600          # px: taller pictures are cut into parts about this high
# After starting the bridge: how long to wait for the open plugin windows (each
# retries every 2 s), and how long no new one has to come before we go on.
PLUGIN_WAIT = float(os.environ.get("FIGARO_PLUGIN_WAIT") or 6)
PLUGIN_SETTLE = 2.2
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
EXT = {"PNG": "png", "JPG": "jpg", "SVG": "svg", "PDF": "pdf"}

START_LOCK_STALE = 60  # s: a start lock this old was left by a call that died

CLI = None           # the figaro module, set by attach()
_started = False
SERVICE = "figaro-bridge"  # what the bridge's `GET /` says it is (bridge.root_handler)
PROBE_TIMEOUT = 3    # s: how long a port has to say what it is
RETRY_PAUSE = 0.5    # s: before a second look at a port that hung up or was silent
_verdicts = {}       # (host, port) -> what probe() found, kept for the life of the process


def attach(cli):
    global CLI
    CLI = cli


def say(text):
    print(text, file=sys.stderr)


def above_zero(text):
    """A whole number from 1 up: --timeout, --tile."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {text!r}")
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {value}")
    return value


# ─── links in arguments ──────────────────────────────────────────────────

def target_and_ids(args):
    """Links in -T and in node ids. A layer link's node-id becomes the id, and
    the link itself the target unless -T names one — the bridge takes a link
    as a target, and says to open that very link when its file is not
    connected. '1-11' becomes '1:11'. A link to a comment is refused where the
    command would change its layer. Returns the target to use."""
    target = getattr(args, "target", None)
    t_link = figma_links.parse(target) if target else None
    t_key = t_link.key if t_link else target if target and figma_links.FILE_KEY.match(target) else None
    links = {}

    def fix(value):
        link = figma_links.parse(value)
        if link:
            cmd = getattr(args, "cmd", None)
            if "#" in link.url and cmd in ("rm", "text", "image", "variant"):
                sys.exit(f"figaro: {value} is a link to a comment, and `figaro {cmd}` would change the layer it is "
                         f"pinned to, often a whole frame, so nothing was done: give a layer link or id")
            if not link.node:
                sys.exit(f"figaro: the link has no node-id — use a link to a layer "
                         f"(Copy link to selection): {value}")
            links.setdefault(link.key, link.url)
            return link.node
        return figma_links.node_id(value) or value

    if getattr(args, "node_id", None):
        args.node_id = fix(args.node_id)
    if getattr(args, "node_ids", None):
        args.node_ids = [fix(v) for v in args.node_ids]
    if getattr(args, "shot", None) not in (None, "", "auto"):
        args.shot = fix(args.shot)
    if len(links) > 1:
        sys.exit("figaro: the links point to different files — one file per call")
    if links:
        key, url = links.popitem()
        if target is None:
            target = url
        elif t_key and t_key != key:
            sys.exit(f"figaro: the layer is from file {key}, but -T is {t_key}")
    return target


# ─── starting the bridge ─────────────────────────────────────────────────

def autostart(host, port):
    """Start the bridge when nothing listens on its port — once per call, and
    only on this machine. Then wait a little for the plugins to reconnect: they
    retry every 2 s. FIGARO_AUTOSTART=0 turns it off."""
    global _started
    if _started or os.environ.get("FIGARO_AUTOSTART", "1") == "0":
        return False
    _started = True
    script, cmd = start_command(port)
    if str(host).strip("[]") not in LOCAL_HOSTS or not script.exists():
        return False
    lock = _start_lock(port)
    try:
        # Another figaro call may have started it while this one waited.
        state = probe(host, port, fresh=True)["state"]
        if state in ("foreign", "refused", "unsure"):  # not ours, or not sure: no bridge on top
            return False
        started = state == "ours" or _start(cmd, port)
    finally:
        if lock:
            try:
                lock.unlink()
            except OSError:
                pass
    if started:
        _wait_for_plugins(host, port)
    return started


def _start_lock(port):
    """Wait while another figaro call starts the bridge, then take the lock: a
    file made only if it isn't there. Parallel first calls must not each start
    one: the second start-bridge.sh stops the first one's bridge, and its pid
    file names a bridge that never got the port. The lock's path, or None
    when there is none to be had."""
    import tempfile
    path = Path(tempfile.gettempdir()) / f"figaro-start-{port}.lock"
    deadline = time.time() + 45
    while time.time() < deadline:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return path
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > START_LOCK_STALE:
                    path.unlink()
            except OSError:
                pass
            time.sleep(0.2)
        except OSError:
            return None
    return None


def hostport(host, port):
    """`host:port` as a URL has it: an IPv6 address goes in square brackets."""
    host = str(host)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


class Unreached(Exception):
    """The connect or the send failed, so nothing was asked; `reason` is the OSError. A failure
    after the request went out (no answer in time, a hang-up) comes out of fetch() as it is."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def fetch(host, port, method, path, body=None, headers=None, timeout=None, limit=None, on_logs=None):
    """One request straight to the bridge: (status, body) for any status, the body up to `limit`
    bytes. Never through a proxy: http.client takes none from the environment, where urllib would
    send http_proxy the token and the script even for 127.0.0.1, or fail and have autostart
    restart a bridge that is fine. And urllib on top of it loads ~10 ms of modules more.
    `on_logs`: an exec sent with "stream" gets its print() lines as they come (bridge.Live)."""
    import http.client
    # "[::1]" as written in a URL: http.client wants it bare (3.9 can't resolve the brackets)
    conn = http.client.HTTPConnection(host.strip("[]"), port, timeout=timeout)
    try:
        try:
            conn.request(method, path, body, dict(headers or {}, Connection="close"))
        except OSError as e:
            raise Unreached(e)
        r = conn.getresponse()
        if on_logs is not None and (r.getheader("Content-Type") or "").startswith(NDJSON):
            return streamed(r, on_logs)
        return r.status, r.read(limit)
    finally:
        conn.close()


NDJSON = "application/x-ndjson"


def streamed(r, on_logs):
    """The bridge's stream of an exec (bridge.Live): each `{"logs": [...]}` line goes to on_logs
    as it comes, and the last line is the reply, with the HTTP status it stands for in `status`.
    A stream cut short is a ConnectionError, as a bridge that hangs up is."""
    for raw in iter(r.readline, b""):
        try:
            line = json.loads(raw)
        except ValueError:
            continue  # not ours: an empty line, say
        if not isinstance(line, dict):
            continue
        if "ok" not in line:
            if isinstance(line.get("logs"), list):
                on_logs([str(x) for x in line["logs"]])
            continue
        status = line.pop("status", r.status)
        return (status if isinstance(status, int) else r.status), json.dumps(line).encode("utf-8")
    raise ConnectionError("the bridge's answer ended before the script did")


def probe(host, port, fresh=False):
    """What holds the bridge's port, by asking `GET /` (no token goes with it):
    {"state": "ours"} when the answer is the bridge's JSON, {"state": "none"}
    when nothing listens (or a sandbox keeps the call off the network: the real
    request tells which), {"state": "foreign", "why": ...} when something
    answers HTTP and is not the bridge, {"state": "refused", "body": ...} for
    the bridge's own refusal of the Host header, and {"state": "unsure", "why":
    ...} when the port hung up or didn't answer in time (a bridge restarting
    does that). The CLI hands the token only to "ours". This is a guard against
    a stray server on the port, not against a program that copies the bridge's
    JSON on purpose.

    One look per process, but only a sure answer is kept: "ours", "foreign" and
    "refused". An empty or unsure port is looked at again; unsure once more
    after RETRY_PAUSE, so a bridge that restarts meanwhile is found."""
    key = (host, port)
    if not fresh and key in _verdicts:
        return _verdicts[key]
    verdict = _look(host, port)
    if verdict["state"] == "unsure":
        time.sleep(RETRY_PAUSE)
        verdict = _look(host, port)
    if verdict["state"] in ("ours", "foreign", "refused"):
        _verdicts[key] = verdict
    else:
        _verdicts.pop(key, None)
    return verdict


def forget(host, port):
    """Drop what is known about the port: the connection failed, so the program
    there may be another one by now."""
    _verdicts.pop((host, port), None)


def _look(host, port):
    import http.client
    try:
        status, raw = fetch(host, port, "GET", "/", timeout=PROBE_TIMEOUT, limit=65536)
    except Unreached as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            return {"state": "unsure", "why": f"GET / got no answer in {PROBE_TIMEOUT} s"}
        if isinstance(e.reason, ConnectionResetError):
            return {"state": "unsure", "why": f"GET / failed: {e.reason}"}
        return {"state": "none"}
    except (TimeoutError, socket.timeout):
        return {"state": "unsure", "why": f"GET / got no answer in {PROBE_TIMEOUT} s"}
    except (http.client.HTTPException, ConnectionError, ValueError) as e:
        return {"state": "unsure", "why": f"GET / failed: {e or type(e).__name__}"}
    except OSError:
        return {"state": "none"}
    if not 200 <= status < 300:
        body = _json(raw)
        if status == 403 and "Host header" in str(body.get("error")):
            return {"state": "refused", "status": 403, "body": body}
        return {"state": "foreign", "why": f"GET / answered HTTP {status}, not the bridge's JSON"}
    if _json(raw).get("service") == SERVICE:
        return {"state": "ours"}
    return {"state": "foreign", "why": f"GET / answered HTTP {status}, not the bridge's JSON"}


def _json(raw):
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def foreign_answer(host, port, why):
    """The CLI's error for a port held by another program, in the shape of
    `figaro._request`'s other failures: {ok, error, hint}, with `foreign`."""
    return {"ok": False, "foreign": True,
            "error": (f"port {port} on {host} is held by another program, not the Figaro bridge "
                      f"({why}); nothing was sent to it and no bridge was started"),
            "hint": (f"free the port: `lsof -nP -iTCP:{port} -sTCP:LISTEN` shows who listens (on "
                     f"Windows `netstat -ano | findstr :{port}`). Another port is no way out: the Figma "
                     "plugin connects to 8788 only")}


def _answers(host, port):
    """The Figaro bridge answers on this port."""
    return probe(host, port, fresh=True)["state"] == "ours"


def _start(cmd, port):
    import subprocess
    import tempfile
    say(f"  no bridge answered on {port} — starting it: {' '.join(cmd)}")
    try:
        # A session of its own: the bridge must outlive this call and whatever
        # process group the agent's shell kills when it is done. Its output goes
        # to a file, not a pipe: on Windows the bridge inherits the script's
        # handles, and a pipe would stay open, and this call wait, until the
        # bridge exits.
        with tempfile.TemporaryFile() as out:
            r = subprocess.run(cmd, env=dict(os.environ, FIGARO_PORT=str(port)),
                               stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                               timeout=40, start_new_session=True)
            out.seek(0)
            printed = out.read().decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        say(f"   ⚠ it did not start: {e}")
        return False
    if r.returncode != 0:
        tail = printed.strip().splitlines()[-5:]
        say("   ⚠ it did not start:\n     " + "\n     ".join(tail))
        return False
    return True


def start_command(port, windows=os.name == "nt"):
    """The script that starts the bridge and the command that runs it:
    start-bridge.sh, or start-bridge.ps1 on Windows, which has no bash."""
    if windows:
        return START_PS1, ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(START_PS1), "-Port", str(port)]
    return START, ["bash", str(START)]


def start_hint(restart=False, windows=os.name == "nt"):
    """The command that starts the bridge by hand on this computer.
    start-bridge.sh restarts a running bridge by itself."""
    if windows:
        return (f'powershell -ExecutionPolicy Bypass -File "{START_PS1}"'
                + (" -Restart" if restart else ""))
    return f"bash {START}"


def _wait_for_plugins(host, port):
    deadline = time.time() + PLUGIN_WAIT
    names, since = [], time.time()
    while time.time() < deadline:
        now = _connected(host, port)
        if now != names:
            names, since = now, time.time()
        elif names and time.time() - since >= PLUGIN_SETTLE:
            break
        time.sleep(0.25)
    if names:
        say("  plugin connected: " + ", ".join(f'"{n}"' for n in names))
    else:
        say("  ⚠ the plugin has not connected yet. If Figma has it open in the background, it "
            "connects by itself within a minute — run the command again; if not, open the file "
            "in Figma and run Plugins → Development → Figaro")


def _connected(host, port):
    try:
        status, raw = fetch(host, port, "GET", "/status", timeout=2)
        if not 200 <= status < 300:
            return []
        return sorted(f.get("name") or "?" for f in json.loads(raw).get("files") or [])
    except (Unreached, OSError, ValueError):
        return []


# ─── reading what came back ──────────────────────────────────────────────

def report(resp):
    """Logs, notices and timing of a reply whose value we print ourselves."""
    CLI._emit(dict(resp, result=None, value=None))


def created_line(changes):
    """Links to the new layers that are not inside other new ones (a build
    without `top`: to the first new layer), for the agent's report."""
    changes = changes or {}
    made = [t for t in changes.get("top") or [] if t.get("url")]
    if not made:
        made = [i for i in changes.get("items") or [] if i.get("op") == "+" and i.get("url")][:1]
    lines = []
    for t in made[:3]:
        name = f'"{t["name"]}" ' if t.get("name") else ""
        lines.append(f"  created: {name}{t['url']}")
    more = len(made) - 3 + (changes.get("topMore") or 0)
    if lines and more > 0:
        lines.append(f"  … and {more} more")
    return "\n".join(lines) or None


# ─── inspect ─────────────────────────────────────────────────────────────

VARIANTS_MAX_NODES = 5000  # layers read for the variants of a set: a big set has many


def _has_hidden(node):
    return bool(node.get("hiddenKids")) or any(_has_hidden(c) for c in node.get("children") or [])


def _variants(args, value):
    """For a component set: what differs between its variants, from a read that
    includes the hidden layers (a layer shown in one variant and hidden in
    another is a difference), or None. Returns (analysis, base, warning). A
    failed second read is not a failure of the command: the first read is
    compared, without the hidden layers, and the warning says so."""
    import variant_diff
    node = value.get("node") or {}
    if node.get("type") != "COMPONENT_SET" or not node.get("children"):
        return None, None, None
    data = value
    warning = None
    if not args.hidden and (value.get("cut") or _has_hidden(node)):
        opts = {"depth": args.depth, "hidden": True, "maxNodes": VARIANTS_MAX_NODES}
        code = f"return await h.inspect({CLI.node_expr(args.node_id)}, {json.dumps(opts)});"
        status, resp = CLI._exec(code, args.timeout, quick=True)
        if resp.get("ok"):
            data = resp.get("value") or {}
        else:
            why = str(resp.get("error") or "no answer").strip().splitlines()[0][:200]
            warning = (f"figaro: the read of the variants' hidden layers failed ({why}); the variants "
                       "are compared without them")
    analysis, base = variant_diff.analyze(data.get("node") or {})
    if analysis and warning:
        analysis["hiddenRead"] = False
    return analysis, base, warning


def cmd_inspect(args):
    import inspect_text
    import variant_diff
    opts = {"depth": args.depth, "hidden": args.hidden}
    code = f"return await h.inspect({CLI.node_expr(args.node_id)}, {json.dumps(opts)});"
    status, resp = CLI._exec(code, args.timeout, quick=True)
    if args.raw or not resp.get("ok"):
        return CLI._emit(resp, raw=args.raw)
    report(resp)
    value = resp.get("value") or {}
    analysis, base, warning = _variants(args, value)
    if warning:
        print(warning, file=sys.stderr)
    if analysis:
        value["variants"] = analysis
    if args.out:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        path = Path(args.out).expanduser()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as e:
            sys.exit(f"figaro: can't write {path}: {e.strerror or e}")
        node = value.get("node") or {}
        summary = {"file": value.get("file"), "node": node.get("id"), "name": node.get("name"),
                   "out": str(path.resolve()), "nodes": value.get("nodes"), "chars": len(text)}
        if analysis:
            summary["variantCount"] = len(analysis["variants"])
        print(json.dumps(summary, ensure_ascii=False))
    elif args.json:
        print(json.dumps(value, ensure_ascii=False))
    elif analysis:
        print(variant_diff.render(value, analysis, base))
    else:
        print(inspect_text.render(value))
    return 0


# ─── shot ────────────────────────────────────────────────────────────────

def each_layer(ids, value):
    """JS that returns `value` (an expression of `n`) for each layer: an id, a
    link or `sel`, the selected layers."""
    CLI.refuse_file(ids)  # shared by shot and link
    return ("const out = [];"
            f"for (const id of {json.dumps(ids)}) {{"
            "  const nodes = id === 'sel' ? figma.currentPage.selection : [await h.resolve(id)];"
            "  if (!nodes.length) throw new Error('nothing is selected in Figma');"
            f"  for (const n of nodes) out.push({value});"
            "}"
            "return out;")


def shot_code(ids, opts, page_bg=False):
    if not page_bg:
        return each_layer(ids, f"await h.shot(n, {json.dumps(opts)})")
    # --bg page: the picture, plus the colour of the layer's page, read in the same script. Figma's
    # export never includes the page's background, so the CLI paints it under the picture.
    return each_layer(ids, "await (async () => {"
                      f" const s = await h.shot(n, {json.dumps(opts)});"
                      " let p = n; while (p && p.type !== 'PAGE') p = p.parent;"
                      " const paints = (p && p.backgrounds) || [];"
                      " const top = Array.isArray(paints) ? paints.find((x) => x.visible !== false) : null;"
                      " const fill = top && top.type === 'SOLID' ? top : null;"
                      " s.bg = fill ? {r: fill.color.r, g: fill.color.g, b: fill.color.b,"
                      " a: fill.opacity == null ? 1 : fill.opacity} : null;"
                      " s.page = p ? p.name : null;"
                      " return s; })()")


_HEX = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def bg_value(text):
    """argparse type of --bg: `page` or a hex colour (#1e1e1e, #fff) -> 'page' | (r, g, b)."""
    text = str(text).strip()
    if text.lower() == "page":
        return "page"
    m = _HEX.match(text)
    if not m:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a background: use `page` (the layer's page colour) or a hex colour "
            "like #1e1e1e or #fff")
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def check_bg(bg, fmt):
    """Exit with a clear message when --bg can't be done: SVG and PDF are vectors, and the
    painting needs Pillow."""
    if bg is None:
        return
    if fmt not in ("png", "jpg"):
        sys.exit(f"figaro: --bg works on PNG and JPG pictures, not {fmt.upper()}: a vector file "
                 "has no background to paint (leave --bg out, or use --format png)")
    try:
        import PIL  # noqa: F401
    except ImportError:
        sys.exit("figaro: --bg needs Pillow to paint the background: venv/bin/pip install -r requirements.txt")


class NoBackground(Exception):
    """--bg page, and the layer's page has no plain colour to paint."""


def check_exec_bg(args):
    """`exec --shot-bg`, before anything is sent: 0, or the exit code after a message on stderr."""
    bg = getattr(args, "shot_bg", None)
    if bg is None:
        return 0
    if args.shot is None:
        say("figaro: --shot-bg needs --shot: it paints the background under that picture")
        return 2
    try:
        check_bg(bg, "png")
    except SystemExit as e:
        say(str(e.code))
        return 2
    return 0


def paint_bg(data, ext, rgb, icc=True):
    """The picture (PNG or JPG bytes) over an opaque background of `rgb`, saved as `ext`."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None  # Figma's own export, not a stranger's file
    im = Image.open(io.BytesIO(data))
    im.load()
    extra = {"icc_profile": im.info["icc_profile"]} if icc and im.info.get("icc_profile") else {}
    top = im.convert("RGBA")
    out = Image.alpha_composite(Image.new("RGBA", top.size, rgb + (255,)), top).convert("RGB")
    buf = io.BytesIO()
    if ext == "jpg":
        out.save(buf, "JPEG", quality=90, **extra)
    else:
        out.save(buf, "PNG", **extra)
    return buf.getvalue()


def page_rgb(bg):
    """The page colour a shot carries ({r, g, b, a} in 0..1), over white when it is see-through."""
    a = min(1.0, max(0.0, float(bg.get("a", 1))))
    return tuple(round((min(1.0, max(0.0, float(bg[k]))) * a + (1 - a)) * 255) for k in "rgb")


def shot_opts(args):
    opts = {k: v for k, v in (("format", args.format), ("scale", args.scale),
                              ("width", args.width)) if v}
    if getattr(args, "svg_text", False):
        opts["outlineText"] = False  # an SVG for code keeps its text as <text>
    if getattr(args, "absolute", False):
        opts["absolute"] = True  # exactly the layer's size, overflow not included
    return opts


def cmd_shot(args):
    bg = getattr(args, "bg", None)
    if bg is not None and args.raw:
        sys.exit("figaro: --bg paints the saved picture; --raw prints Figma's export as it is")
    check_bg(bg, args.format)
    opts = shot_opts(args)
    if bg is not None and args.format == "jpg":
        opts["format"] = "png"  # Figma's JPG has no alpha: paint a PNG and encode the JPG once, here
    status, resp = CLI._exec(shot_code(args.node_ids, opts, bg == "page"), args.timeout, quick=True)
    if args.raw or not resp.get("ok"):
        return CLI._emit(resp, raw=args.raw)
    report(resp)
    empties = []
    try:
        lines = save_shots(resp.get("value") or [], args.out, args.tile, empties, bg,
                           jpg=args.format == "jpg")
    except NoBackground as e:
        sys.exit(f"figaro: --bg page: {e}; give the colour: --bg '#1e1e1e'")
    except OSError as e:
        sys.exit(f"figaro: can't save the pictures in {e.filename or args.out}: {e.strerror or e}")
    for line in lines:
        print(line)
    return 3 if empties else 0  # 3: the picture was made and shows nothing


def shot_after(args, resp):
    """`exec --shot [id]`: a picture of what the script made — the id given,
    else the node the script returned, else the first layer it created."""
    target = args.shot if args.shot not in ("", "auto") else made_by(resp)
    if not target:
        say("  ⚠ --shot: nothing to shoot — the script returned no id and created nothing; "
            "give one: --shot <id>")
        return 1
    bg = getattr(args, "shot_bg", None)
    check_bg(bg, "png")
    status, shot = CLI._exec(shot_code([target], {"format": "png"}, bg == "page"),
                             args.timeout, quick=True)
    if not shot.get("ok"):
        say(f"  ⚠ --shot {target}: {shot.get('error')}")
        return 1
    empties = []
    try:
        lines = save_shots(shot.get("value") or [], None, TILE, empties, bg)
    except NoBackground as e:  # the script has run: only the picture failed
        say(f"  ⚠ --shot {target}: --shot-bg page: {e}; give a colour: figaro shot {target} --bg '#1e1e1e'")
        return 1
    for line in lines:
        print(line)
    if empties:  # the script has run; the picture shows nothing
        say(f"  ⚠ --shot {target}: {empties[0]}")
        return 3
    return 0


_ID = re.compile(r"^I?\d+:\d+(?:;\d+:\d+)*$")


def made_by(resp):
    value = resp.get("value")
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, str) and _ID.match(value):
        return value
    if isinstance(value, dict):
        for key in ("id", "node", "frame", "instance_id", "clone_id"):
            if isinstance(value.get(key), str) and _ID.match(value[key]):
                return value[key]
    changes = resp.get("changes") or {}
    for item in (changes.get("top") or []) + (changes.get("items") or []):
        if item.get("op", "+") == "+" and item.get("type") != "STYLE":
            return item.get("id")
    return None


def save_shots(shots, out_dir=None, tile=TILE, empties=None, bg=None, jpg=False):
    """Write each shot to a file, a tall one in parts; lines to print. A picture that shows nothing
    gets `no picture: <reason>` before its path, and its reason goes into `empties`. `bg`: `page`
    or (r, g, b), painted under a PNG or JPG; the default leaves Figma's export as it is."""
    lines = []
    if bg == "page":  # before any file is written: a page without a colour fails the whole call
        for s in shots:
            if not s.get("bg"):
                raise NoBackground(f"the page of {s.get('id')} has no plain colour as its background "
                                   "(it is a gradient, an image or nothing)")
    for s in shots:
        data = base64.b64decode(s["data"])
        if bg is not None and s.get("format") in ("PNG", "JPG"):
            if jpg:  # asked as a PNG (cmd_shot), saved as a JPG: encoded once, after painting
                s = dict(s, format="JPG")
            data = paint_bg(data, EXT[s["format"]], page_rgb(s["bg"]) if bg == "page" else bg)
        folder = Path(out_dir).expanduser() if out_dir else SHOTS / _safe(s.get("fileKey") or s.get("file") or "file")
        folder.mkdir(parents=True, exist_ok=True)
        stem, ext = _safe(s["id"]), EXT.get(s.get("format"), "png")
        first = len(lines)
        # What an earlier shot of this layer left, a picture or its parts, and
        # nothing else: with -o the folder is the caller's own.
        ours = re.compile(re.escape(stem) + r"(?:-p\d+)?\.(?:png|jpg|svg|pdf)")
        for old in folder.glob(f"{stem}*"):
            if ours.fullmatch(old.name):
                old.unlink()
        parts, why = split_image(data, ext, tile)
        how = f"{s['scale']}×" if s.get("scale") else f"{s['width']} px" if s.get("width") else ""
        for i, (blob, size, rows) in enumerate(parts, 1):
            path = folder / (f"{stem}.{ext}" if len(parts) == 1 else f"{stem}-p{i}.{ext}")
            path.write_bytes(blob)
            line = str(path)
            if size:
                line += f"  {size[0]}×{size[1]}"
            if rows:
                line += f" · part {i}/{len(parts)}, y {rows[0]}–{rows[1]}"
            if i == 1:
                name = s.get("name")
                line += f' · "{name}"' + (f" {how}" if how else "")
            lines.append(line)
        if why:
            lines.append(f"  ⚠ {why}")
        empty = empty_shot(s, parts[0][1])
        if empty:
            lines.insert(first, f"no picture: {empty.replace('the picture is empty: ', '', 1)}")
            if empties is not None:
                empties.append(empty)
    return lines


def empty_shot(s, size):
    """Why the picture shows nothing, or None. Figma exports a hidden layer, a layer inside a
    hidden one and a layer with nothing to draw as an empty 1×1 picture, and says nothing."""
    hidden = s.get("hidden")
    if hidden and size in (None, (1, 1)):
        if hidden is True:
            where, which = "it is hidden", "it"
        else:
            where = f'"{hidden.get("name")}" {hidden.get("id")}, a layer above it, is hidden'
            which = f'"{hidden.get("name")}"'
        return (f"the picture is empty: {where}, and Figma draws nothing for a hidden layer. To see it, "
                f"show {which} in a script (visible = true), shoot, and hide it again")
    if size == (1, 1):
        return ("the picture is 1×1: the layer has nothing Figma can draw (no width or height, or "
                "nothing visible in it)")
    return None


def split_image(data, ext, tile):
    """[(bytes, (w, h), (y0, y1) | None)], reason-not-split | None."""
    size = image_size(data, ext)
    if not size or ext not in ("png", "jpg") or size[1] <= tile * 1.15:
        return [(data, size, None)], None
    try:
        from PIL import Image
    except ImportError:
        return [(data, size, None)], ("the picture is tall, and cutting it needs Pillow: "
                                      "venv/bin/pip install -r requirements.txt")
    Image.MAX_IMAGE_PIXELS = None  # Figma's own export, not a stranger's file
    im = Image.open(io.BytesIO(data))
    im.load()
    w, h = im.size
    n = math.ceil(h / tile)
    step = math.ceil(h / n)
    extra = {"icc_profile": im.info["icc_profile"]} if im.info.get("icc_profile") else {}
    parts = []
    for i in range(n):
        y0, y1 = i * step, min(h, (i + 1) * step)
        part = im.crop((0, y0, w, y1))
        buf = io.BytesIO()
        if ext == "jpg":
            part.convert("RGB").save(buf, "JPEG", quality=90, **extra)
        else:
            part.save(buf, "PNG", **extra)
        parts.append((buf.getvalue(), (w, y1 - y0), (y0, y1)))
    return parts, None


def image_size(data, ext):
    """(width, height) from a PNG or JPEG header; None otherwise."""
    if ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if ext == "jpg" and data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data) and data[i] == 0xFF:
            marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + length
    return None


def _safe(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(text).replace(":", "-").replace(";", "_"))


# ─── link ────────────────────────────────────────────────────────────────

def cmd_link(args):
    code = each_layer(args.node_ids, "{id: n.id, name: n.name, url: h.link(n)}")
    status, resp = CLI._exec(code, args.timeout, quick=True)
    if args.raw or not resp.get("ok"):
        return CLI._emit(resp, raw=args.raw)
    report(resp)
    for item in resp.get("value") or []:
        print(f"{item.get('url') or '(the file has no key, so no link)'}  \"{item.get('name')}\"")
    return 0


# ─── snap and diff ───────────────────────────────────────────────────────

def cmd_snap(args):
    import snapshots
    return snapshots.run_snap(args, CLI)


def cmd_diff(args):
    import snapshots
    return snapshots.run_diff(args, CLI)


def snap_after_done(snap):
    """`done` keeps how the frames the agent changed look now. Nothing here may fail `done`."""
    try:
        import snapshots
        lines = snapshots.after_done(snap, CLI._request, CLI.AGENT, CLI.TARGET)
    except Exception as e:  # a snapshot is a convenience: the designer's note is what `done` is for
        lines = [f"  ⚠ couldn't keep how the frames look now: {e or type(e).__name__}"]
    for line in lines:
        say(line)


# ─── ds ──────────────────────────────────────────────────────────────────

def cmd_ds(args):
    import catalog
    return catalog.run(args, CLI)


# ─── libs ────────────────────────────────────────────────────────────────

def cmd_libs(args):
    import library_report
    return library_report.run(args, CLI)


# ─── comments ────────────────────────────────────────────────────────────

def cmd_comments(args):
    """Open comments of the file: the bridge reads them with the designer's token, and one quick
    read in the file says what each pin is on."""
    import comments_text
    cid = _asked_comment(args.file)
    if args.file and not CLI.TARGET:
        CLI.TARGET = args.file
    payload = {k: v for k, v in (("target", CLI.TARGET), ("agent", CLI.AGENT), ("comment", cid)) if v}
    narrowed = args.since or args.max is not None
    if cid and narrowed:
        say("  ⚠ a link to a comment shows that one thread: --max and --since were not used")
        narrowed = False
    if narrowed:
        payload.update({k: v for k, v in (("since", args.since), ("max", args.max)) if v not in (None, "")})
    status, resp = CLI._request("POST", "/comments", payload, timeout=45)
    if status == 404 and not resp.get("missing"):  # an older bridge has no such route (a missing file is a 409)
        resp = {"ok": False, "error": "the bridge runs code older than `figaro comments`",
                "hint": "restart it when no other agent is using it:  " + start_hint(restart=True)}
    if cid and resp.get("ok") and not resp.get("comment"):  # an older bridge ignored it: all the open ones
        resp = comments_text.pick(resp, cid) or {
            "ok": False,
            "error": f"comment #{cid} isn't among the open comments the bridge listed: it may be resolved"
                     + (" or past the ones it lists" if resp.get("cut") else "")
                     + ". The bridge runs older code: restart it to show resolved ones",
            "hint": "restart it when no other agent is using it:  " + start_hint(restart=True)}
    if not resp.get("ok"):
        if args.raw:
            return CLI._emit(resp, raw=True)
        print(f"figaro: {resp.get('error', 'comments failed')}", file=sys.stderr)
        if resp.get("hint"):
            print(f"   hint: {resp['hint']}", file=sys.stderr)
        return 1
    threads = resp.get("comments") or []
    answers, note = None, None
    if narrowed and "limit" not in resp:
        say("  ⚠ the bridge runs code older than --max and --since: they were ignored")
    code = comments_text.pin_code(threads) if resp.get("connected") else None
    if code:
        _, got = CLI._exec(code, args.timeout, quick=True)
        if got.get("ok") and isinstance(got.get("value"), list):
            answers = {a["id"]: a for a in got["value"] if isinstance(a, dict) and a.get("id")}
        else:
            note = got.get("error") or "no answer"
    if args.raw:
        resp["pins"] = answers
        return CLI._emit(resp, raw=True)
    for line in comments_text.render(resp, answers):
        print(line)
    if note:
        say(f"  ⚠ layer names are missing: {note}")
    elif not resp.get("connected") and threads:
        say("  ⚠ the file isn't open with Figaro, so the layers are listed by id only")
    return 0


def _pin_point(text):
    """--at "X,Y": px from the layer's top left corner."""
    try:
        x, y = (float(v) for v in text.split(","))
    except ValueError:
        sys.exit(f"figaro: --at is X,Y in px from the layer's top left corner, such as 40,12: {text}")
    return [int(v) if v.is_integer() else v for v in (x, y)]


def _link_file(link, what):
    """The file of a link becomes the target, over a -T by name or doc id too: that can't be
    compared with the link, and the link names its file exactly. A -T that is a key or a link
    to another file is a mistake."""
    t_link = figma_links.parse(CLI.TARGET) if CLI.TARGET else None
    t_key = t_link.key if t_link else CLI.TARGET if CLI.TARGET and figma_links.FILE_KEY.match(CLI.TARGET) else None
    if t_key and t_key != link.key:
        sys.exit(f"figaro: the {what} is from file {link.key}, but -T is {t_key}")
    if not t_key:  # no -T, or a name
        CLI.TARGET = link.url


def _asked_comment(file):
    """The comment `figaro comments` is asked about, named by the link given (the argument, else
    -T); None when that is no link to a comment."""
    link = figma_links.parse(file or CLI.TARGET)
    if not link or not link.comment:
        return None
    if file:
        _link_file(link, "comment")
    return link.comment


def _thread_root(cid):
    """(the comment that starts the thread of `cid`, None): Figma takes replies only to that one.
    (None, the bridge's answer) when the file has no such comment; (None, None) when the bridge
    can't say."""
    import comments_text
    payload = {k: v for k, v in (("target", CLI.TARGET), ("agent", CLI.AGENT), ("comment", cid)) if v}
    _, resp = CLI._request("POST", "/comments", payload, timeout=45)
    if resp.get("missing"):
        return None, resp
    if resp.get("ok"):
        one = resp if resp.get("comment") else comments_text.pick(resp, cid)
        if one:
            return one["comments"][0]["id"], None
    return None, None


def _layer_of(value):
    """The layer a new comment goes on: an id, a link (its file becomes the target) or `sel`."""
    link = figma_links.parse(value)
    # any "#" part: a stray character after the id must not post a new public comment either
    if value.startswith("#") or (link and "#" in link.url):
        answer = value if not link or link.comment else "<the comment's link, with nothing after its #<id>>"
        sys.exit(f'figaro: {value} names a comment, so nothing was posted: answer its thread with '
                 f'--reply "{answer}", or give a layer link or id for a new comment')
    if link:
        if not link.node:
            sys.exit(f"figaro: the link has no node-id — use a link to a layer (Copy link to selection): {value}")
        _link_file(link, "layer")
        return link.node
    if value == "page":
        sys.exit("figaro: a comment goes on a layer, not on the page: give the id or link of a layer, or sel")
    return value if value == "sel" else figma_links.node_id(value) or value


def cmd_comment(args):
    """Write in the file's Figma comments with the designer's token: a new comment on a
    layer, a reply in a thread, a reaction, or deleting a comment Figaro posted."""
    import comments_text
    words = list(args.words or [])
    cid = next((v for v in (args.reply, args.react, args.delete) if v is not None), None)
    payload = {"agent": CLI.AGENT} if CLI.AGENT else {}
    layer, linked, root = None, None, None
    if cid is not None:
        cid = cid.lstrip("#")
        if args.at:
            sys.exit("figaro: --at is for a new comment on a layer")
        link = figma_links.parse(cid)
        if link:
            if not link.comment:
                sys.exit("figaro: the link names no comment: give the comment's own link, which ends in "
                         "#<id>, or the id")
            _link_file(link, "comment")
            linked = cid = link.comment
        if args.reply is not None:
            if not words:
                sys.exit('figaro: comment --reply <id> "<text>": the text is missing')
            payload.update(reply=cid, message=" ".join(words))
        elif args.react is not None:
            if len(words) > 1:
                sys.exit("figaro: comment --react <id> [<emoji>]: one shortcode, such as :white_check_mark:")
            payload["react"] = cid
            if words:
                payload["emoji"] = words[0]
        else:
            if words:
                sys.exit("figaro: comment --delete <id> takes nothing else")
            payload["delete"] = cid
        if linked and args.reply is not None:
            root, gone = _thread_root(linked)
            if gone:
                if args.raw:
                    return CLI._emit(gone, raw=True)
                say(f"figaro: {gone.get('error')}")
                return 1
            payload["reply"] = root or linked
    else:
        if len(words) < 2:
            sys.exit('figaro: comment <layer> "<text>": the layer (an id, a link or sel), then the text')
        node, text = _layer_of(words[0]), " ".join(words[1:])
        at = _pin_point(args.at) if args.at else None
        _, got = CLI._exec(comments_text.layer_code(node, at), args.timeout, quick=True)
        if not got.get("ok"):
            say(f"figaro: {got.get('error') or 'no answer'}")
            say("   a new comment goes on a layer of a file open in Figma with Figaro: Figaro looks the "
                "layer up there first")
            return 1
        layer = got.get("value") if isinstance(got.get("value"), dict) else {"gone": True}
        if layer.get("gone"):
            sys.exit("figaro: nothing is selected in Figma" if node == "sel"
                     else f"figaro: no layer {node} in this file: check the id and -T")
        if layer.get("isPage"):
            sys.exit("figaro: a comment goes on a layer, not on the page: give the id or link of a layer")
        pin = layer.get("pin") or {}
        payload.update(message=text, node=pin.get("node") or layer["id"],
                       at={"x": pin.get("x", 0), "y": pin.get("y", 0)})
    if CLI.TARGET:
        payload["target"] = CLI.TARGET
    status, resp = CLI._request("POST", "/comment", payload, timeout=45)
    if status == 404 and not resp.get("missing"):  # an older bridge has no such route
        resp = {"ok": False, "error": "the bridge runs code older than `figaro comment`",
                "hint": "restart it when no other agent is using it:  " + start_hint(restart=True)}
    if (linked and args.reply is not None and not root and not resp.get("ok") and not resp.get("hint")
            and not (resp.get("needs_token") or resp.get("token_rejected"))):  # the token is another matter
        resp["hint"] = ("the bridge couldn't name the thread's first comment, and Figma takes a reply only on "
                        "that one: try again, give a link to the thread's first comment, or restart the bridge "
                        "when no other agent is using it:  " + start_hint(restart=True))
    if args.raw:
        return CLI._emit(resp, raw=True)
    if not resp.get("ok"):
        say(f"figaro: {resp.get('error', 'comment failed')}")
        if resp.get("hint"):
            say(f"   hint: {resp['hint']}")
        return 1
    for line in comments_text.posted(resp, layer):
        print(line)
    if linked and args.reply is not None and payload["reply"] != linked:
        print(f"  the link is to the reply #{linked}: answered in its thread")
    return 0


# ─── notes ───────────────────────────────────────────────────────────────

NOTES_WAIT = 600   # s: --wait asks again for this long; the bridge stops the notes at 10 minutes too


def cmd_notes(args):
    """The designer's answer to the reviewer's notes on what this agent changed: once, then it is
    gone. --wait holds until they answer; one call to the bridge holds up to a minute."""
    import review_text
    agent = CLI.AGENT or "agent"
    payload = {k: v for k, v in (("target", CLI.TARGET), ("agent", CLI.AGENT)) if v}
    payload["wait"] = bool(args.wait)
    end = time.monotonic() + NOTES_WAIT
    while True:
        status, resp = CLI._request("POST", "/notes", payload, timeout=75)
        if status == 404:  # an older bridge has no such route
            resp = {"ok": False, "error": "the bridge runs code older than `figaro notes`",
                    "hint": "restart it when no other agent is using it:  " + start_hint(restart=True)}
        if resp.get("ok") and resp.get("state") == "pending" and args.wait and time.monotonic() < end:
            continue
        break
    if args.raw:
        return CLI._emit(resp, raw=True)
    if not resp.get("ok"):
        print(f"figaro: {resp.get('error', 'notes failed')}", file=sys.stderr)
        if resp.get("hint"):
            print(f"   hint: {resp['hint']}", file=sys.stderr)
        return 1
    if resp.get("state") == "pending" and args.wait:  # the minutes ran out before the bridge's did
        resp["state"] = "expired"
    for line in review_text.render(resp, agent):
        print(line)
    return 0


# ─── --lib ───────────────────────────────────────────────────────────────

def read_libs(paths):
    """--lib files (or FIGARO_LIB, separated by ':') as [{name, code}]."""
    if not paths:
        paths = [p for p in os.environ.get("FIGARO_LIB", "").split(os.pathsep) if p]
    libs = []
    for p in paths:
        path = Path(p).expanduser()
        try:
            libs.append({"name": path.name, "code": path.read_text(encoding="utf-8-sig")})
        except OSError as e:
            sys.exit(f"figaro: --lib {p}: {e.strerror}")
        except UnicodeDecodeError:
            sys.exit(f"figaro: --lib {p}: not UTF-8 text")
    return libs


# ─── image ───────────────────────────────────────────────────────────────

IMAGE_MAX_PX = 4096                  # Figma's createImage: at most 4096 px in width and in height
IMAGE_MAX_BYTES = 30 * 1024 * 1024   # one file; as base64 that is exactly IMAGE_MAX_BASE64
IMAGE_MAX_BASE64 = 40 * 1024 * 1024  # all files of a call, counted as the bridge does (bridge_exec.IMAGES_SIZE)
IMAGE_MODES = ("fill", "fit", "crop", "tile")
IMAGE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}$")


def sniff_image(data):
    """("png" | "jpg" | "gif", (width, height) | None) from the first bytes of a
    file, or None when it is none of the three Figma takes. The size is None when
    it can't be read from the header: Figma then has the say."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", image_size(data, "png")
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", image_size(data, "jpg")
    if data[:6] in (b"GIF87a", b"GIF89a"):
        size = (int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")) \
            if len(data) >= 10 else None
        return "gif", size
    return None


def read_image(path_text, label):
    """(bytes, format) of a picture file, checked as far as Figma will: sys.exit
    with the reason in English, here, instead of a timeout from the plugin."""
    path = Path(path_text).expanduser()
    try:
        size = path.stat().st_size
        if size > IMAGE_MAX_BYTES:
            sys.exit(f"figaro: {label}: {path.name} is {size / 1048576:.1f} MB; the limit is "
                     f"{IMAGE_MAX_BYTES // 1048576} MB — shrink it first")
        data = path.read_bytes()
    except OSError as e:
        sys.exit(f"figaro: {label}: {path_text}: {e.strerror or e}")
    if not data:
        sys.exit(f"figaro: {label}: {path.name} is empty")
    found = sniff_image(data)
    if not found:
        head = data[:200].lstrip().lower()
        why = ("an SVG is vector, not a picture: figma.createNodeFromSvg(text) in `figaro exec` "
               "makes layers of it" if head.startswith((b"<svg", b"<?xml"))
               else "Figma takes only PNG, JPEG and GIF — convert it first (WebP, HEIC, TIFF and "
                    "the like are refused)")
        sys.exit(f"figaro: {label}: {path.name} is not a PNG, JPEG or GIF: {why}")
    fmt, dims = found
    if dims and (min(dims) < 1 or max(dims) > IMAGE_MAX_PX):
        what = "has no pixels" if min(dims) < 1 else (
            f"is {dims[0]}x{dims[1]} px; Figma takes up to {IMAGE_MAX_PX} px in width and in height")
        sys.exit(f"figaro: {label}: {path.name} {what} — scale it down first "
                 f"(macOS: `sips -Z {IMAGE_MAX_PX} {path.name} --out smaller.{fmt}`)")
    return data, fmt


def read_images(specs):
    """--image NAME=FILE (repeatable) as [{name, data}], data in base64; the
    bytes go in the request's body, never in a command line."""
    images, total = [], 0  # total: base64 characters, which round each file up
    for spec in specs or []:
        name, eq, file = spec.partition("=")
        if not eq or not file or not IMAGE_NAME.match(name):
            sys.exit(f"figaro: --image {spec}: use NAME=FILE, the name of letters, digits, . _ -")
        if any(i["name"] == name for i in images):
            sys.exit(f"figaro: --image: the name {name} is used twice")
        data, _ = read_image(file, f"--image {name}")
        encoded = base64.b64encode(data).decode("ascii")
        total += len(encoded)
        if total > IMAGE_MAX_BASE64:
            sys.exit(f"figaro: --image: the files are over {IMAGE_MAX_BYTES // 1048576} MB together")
        images.append({"name": name, "data": encoded})
    return images


def cmd_image(args):
    data, _ = read_image(args.file, "image")  # its errors say "figaro: image: …", not "--image image"
    images = [{"name": "image", "data": base64.b64encode(data).decode("ascii")}]
    code = (f"const n = {CLI.node_expr(args.node_id)};"
            f"if (!n) throw new Error('node not found: ' + {json.dumps(args.node_id)});"
            f"return h.image(n, 'image', {json.dumps(args.mode)});")
    return CLI._run(args, code, images=images)


# ─── argparse ────────────────────────────────────────────────────────────

def add_exec_flags(p):
    p.add_argument("--lib", action="append", metavar="FILE",
                   help="a JS file whose top-level functions and consts the script gets as "
                        "lib.<name>; sent to the plugin once, then by its hash (env FIGARO_LIB)")
    p.add_argument("--shot", nargs="?", const="auto", metavar="ID",
                   help="a picture after the script: of ID, else of what it returned or created")
    p.add_argument("--shot-bg", type=bg_value, metavar="page|#HEX",
                   help="paint a background under the --shot picture: `page` (the layer's page "
                        "colour) or a hex colour; needs Pillow")
    p.add_argument("--image", action="append", metavar="NAME=FILE",
                   help="a PNG, JPEG or GIF the script fills a layer with: h.image(node, \"NAME\"); "
                        "repeatable, up to 30 MB together")


def add_parsers(sub, common):
    p = sub.add_parser("inspect", help="everything about a layer, with the keys of its "
                                       "components, styles and variables")
    common(p)
    p.add_argument("node_id", help="node id, Figma link, `sel` or `page`")
    p.add_argument("--depth", type=int, default=8)
    p.add_argument("--hidden", action="store_true", help="list hidden layers too")
    p.add_argument("--json", action="store_true", help="print the data as JSON")
    p.add_argument("-o", "--out", metavar="FILE", help="write the JSON to FILE")

    p = sub.add_parser("snap", help="remember how layers look now, for `figaro diff` (`done` does it "
                                    "by itself for the frames you changed)")
    common(p)
    p.add_argument("node_ids", nargs="+", help="node ids, Figma links, `sel` for every selected layer, "
                                               "`page` for each top-level layer of the open page")

    p = sub.add_parser("diff", help="what changed in a layer since it was snapped: each layer and "
                                    "what differs, such as a fill, padding or a text")
    common(p)
    p.add_argument("node_id", help="node id, Figma link, `sel`, or `page` for every snapped top-level "
                                   "layer of the open page")
    p.add_argument("--all", action="store_true", help="list every changed layer (60 at most without it)")
    p.add_argument("--json", action="store_true", help="print the data as JSON")

    p = sub.add_parser("shot", help="pictures of layers, saved as files an agent can open")
    common(p)
    p.add_argument("node_ids", nargs="+", help="node ids, Figma links, `sel` for every selected layer")
    p.add_argument("--scale", type=float, help="default: 2 up to 800 px wide, else 1, at most 1600 px")
    p.add_argument("--width", type=int, help="picture width in px")
    p.add_argument("--format", choices=["png", "jpg", "svg", "pdf"], default="png")
    p.add_argument("--svg-text", action="store_true", help="SVG: keep text as <text>, not outlines")
    p.add_argument("--bg", type=bg_value, metavar="page|#HEX",
                   help="PNG and JPG: paint a background under the picture, so light content on a dark "
                        "page stays visible: `page` (the layer's page colour) or a hex colour. "
                        "Default: transparent, as Figma exports it. Needs Pillow")
    p.add_argument("--absolute", action="store_true",
                   help="exactly the layer's size, even if children or effects stick out of it")
    p.add_argument("--tile", type=above_zero, default=TILE,
                   help=f"cut taller pictures into parts (default {TILE} px)")
    p.add_argument("-o", "--out", metavar="DIR", help=f"folder (default {SHOTS}/<file key>)")

    p = sub.add_parser("image", help="fill a layer with a picture from a file (PNG, JPEG, GIF), "
                                     "instead of its fills")
    common(p)
    p.add_argument("node_id", help="node id or Figma link of a frame, rectangle or shape; "
                                   "`sel` for the first selected layer")
    p.add_argument("file", help="the picture: PNG, JPEG or GIF, up to 4096 px wide and high")
    p.add_argument("--mode", choices=IMAGE_MODES, default="fill",
                   help="fill covers the layer (default), fit shows the whole picture, "
                        "crop, tile repeats it")

    p = sub.add_parser("comments", help="the file's open Figma comments: who, what, the replies, and the "
                                        "layer each is pinned to; with a link to a comment, that one thread, "
                                        "resolved or not (needs the designer's Figma token)")
    common(p)
    p.add_argument("file", nargs="?", default=None,
                   help="a Figma link or file key; default: the connected file, or -T")
    p.add_argument("--max", type=int, default=None, metavar="N",
                   help="list at most the N newest open threads (1 to 1000; 200 without it)")
    p.add_argument("--since", default=None, metavar="DATE",
                   help="only threads with activity (the comment or a reply) on or after YYYY-MM-DD, "
                        "or a full ISO time; UTC unless it names a zone")

    p = sub.add_parser("comment", help="write in the file's Figma comments: a new one on a layer, a reply "
                                       "(--reply), a reaction (--react), or delete one Figaro posted "
                                       "(--delete); needs the designer's Figma token")
    common(p)
    p.add_argument("words", nargs="*", metavar="<layer> <text>",
                   help="the layer (an id, a layer link or sel) and the text; with --reply only the "
                        "text; with --react an emoji shortcode, :white_check_mark: if none")
    act = p.add_mutually_exclusive_group()
    act.add_argument("--reply", metavar="ID|LINK", help="reply in the thread of this comment, by the id "
                                                        "`figaro comments` prints after # or a link to it")
    act.add_argument("--react", metavar="ID|LINK", help="react to this comment: an emoji shortcode, "
                                                        ":white_check_mark: if none")
    act.add_argument("--delete", metavar="ID|LINK", help="delete a comment Figaro posted")
    p.add_argument("--at", metavar="X,Y", help="where the pin goes in the layer, px from its top left "
                                               "corner (default: a little in from it)")

    p = sub.add_parser("ds", help="a library's published components and styles, with their keys "
                                  "(needs the designer's Figma token; no plugin or open file)")
    common(p)
    p.add_argument("words", nargs="*", metavar="<library> <words>",
                   help="a link to the library file or its key, then words to find (without the library: "
                        "every one kept on this computer; without words: what it has). -T is not read")
    p.add_argument("--refresh", action="store_true", help="read the library again now (by itself: after a day)")
    p.add_argument("--json", action="store_true", help="print the data as JSON")
    p.add_argument("--limit", type=above_zero, default=30, metavar="N", help="matches shown (default 30)")

    p = sub.add_parser("libs", help="the libraries a file uses, what of them is dead or foreign, and "
                                    "(--publish) what a library file has still to publish")
    common(p)
    p.add_argument("node_id", nargs="?", default=None, metavar="page|file|<layer>",
                   help="what to look at: the open page (default), every page, a layer (an id or a "
                        "link) or `sel`")
    p.add_argument("--publish", action="store_true",
                   help="the file's own components, styles and variables that are new or changed since "
                        "it was last published; publishes nothing")
    p.add_argument("--json", action="store_true", help="print the data as JSON")
    p.add_argument("--all", action="store_true", help="every line (30 a section without it)")

    p = sub.add_parser("notes", help="the designer's answer to the reviewer's notes on what you changed "
                                     "(after figaro done says the reviewer is on); read once")
    common(p)
    p.add_argument("--wait", action="store_true",
                   help="wait for their answer, up to 10 minutes")

    p = sub.add_parser("link", help="clickable links to layers, for reports")
    common(p)
    p.add_argument("node_ids", nargs="+", help="node ids, `sel` for every selected layer")


def fix_exec_args(args):
    """`exec --shot "<js>"`: argparse gives the code to --shot — hand it back."""
    shot = getattr(args, "shot", None)
    if (shot not in (None, "auto") and not args.code and not args.file and not args.stdin
            and not (shot in ("page", "sel") or figma_links.node_id(shot) or figma_links.parse(shot))):
        args.code, args.shot = shot, "auto"
