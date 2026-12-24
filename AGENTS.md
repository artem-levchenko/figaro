# Figaro — notes for contributors and coding agents

Figaro lets AI agents work in Figma Desktop. `figaro.py` (the CLI) sends a script over HTTP to `bridge.py`
(aiohttp on 127.0.0.1:8788), and the bridge passes it over a WebSocket to the Figma development plugin in
`plugin/` (`code.js` runs in Figma's sandbox, `ui.html` is the plugin's window). The plugin runs the script as
the body of an async function in strict mode that gets `figma`, `print`, `h` and `lib` (`compileScript`). Each
Figma file has its own queue: one script at a time per file, so parallel agents never interleave their edits.

How agents *use* Figaro is the skill in `skill/figaro/` (`SKILL.md` and `references/`), in the open Agent
Skills format. `tools/install.sh` (macOS, Linux) and `tools/install.ps1` (Windows) install the `figaro` command
and link the skill into `~/.claude/skills` (Claude Code) and `~/.agents/skills` (Codex and other agents).

## Setting Figaro up for someone

When a user gives you this repository's link and asks you to set it up:

1. Clone it into `$HOME/figaro`, unless they name another folder; if it is there already, `git pull` in it
   instead. (In PowerShell write `$HOME`: `~` in an argument of `git` makes a folder named `~`.)
2. Run the installer. It is safe to run again, and it never overwrites what it didn't make.
   - macOS, Linux: `bash $HOME/figaro/tools/install.sh`
   - Windows, from PowerShell or Git Bash: `powershell -ExecutionPolicy Bypass -File $HOME/figaro/tools/install.ps1`

   It needs Python 3.9+. On a Mac without it, `xcode-select --install` brings `python3`; on Windows, the
   installer from python.org with *Add python.exe to PATH* ticked; Debian and Ubuntu also need `python3-venv`.
   If the installer prints a note about PATH, follow it; until then call the command by the full path it
   printed.
3. Ask the user to do the two steps only they can do, in Figma Desktop: **Plugins → Development → Import plugin
   from manifest…** with the full path to `plugin/manifest.json`, then **Plugins → Development → Figaro** in
   the file they want to work in. The browser version of Figma can't run development plugins; on Linux the
   desktop app is the unofficial figma-linux.
4. Run `figaro doctor` and fix what it reports, until every line starts with ✓.
5. Tell them that agents get the skill in their next session, and that an agent that runs commands in a
   sandbox has to be allowed to run `figaro` outside it (README, "Let your agent run figaro").

WSL2: install inside WSL with `install.sh`. Figma on Windows reaches the bridge in WSL through `localhost`,
but imports a plugin only from a Windows folder: copy `plugin/` to one (`/mnt/c/Users/<name>/figaro-plugin`)
and import it from there, and copy it again after every update.

## Commands

```sh
python3 -m venv venv && venv/bin/pip install -r requirements-dev.txt   # once after cloning
venv/bin/python -m pytest -q             # bridge, board, update, CLI, queue, fuzz, stress; no Figma needed
venv/bin/python -m pytest -q -n 4 --dist loadgroup   # the same on four workers, in about a quarter of the time
/usr/bin/python3 -m venv /tmp/figaro-py39 && /tmp/figaro-py39/bin/pip install -q -r requirements-dev.txt
/tmp/figaro-py39/bin/python -m pytest -q # the same on macOS's own python3 (3.9), the oldest we support
node tests/helpers.test.js               # pure helpers of plugin/code.js on a stub of Figma
node tests/imports.test.js               # a hung import: the short limit after it, the helpers' copy from the page
node tests/plugin.test.js                # the plugin writes nothing to the file; the document id is the fileKey;
                                         # links open only the project's pages and Figma's help, the old address as the new;
                                         # `close` (the ✕ on its island) closes it
node tests/audit.test.js                 # h.audit: every rule flagged and quiet, the cap, the bounded walk, h.ck()
node tests/exec.test.js                  # the exec core: change reports, Cmd+Z, read-only, undo, error lines
node tests/commands.test.js              # links, quick reads, --lib, inspect, shot, fonts, auto-layout, find
node tests/ui.test.js                    # the plugin window: islands, buttons; the tone plays only during scripts
node tests/window.test.js                # the window's height and place: grows down, moves up, comes back, scrolls
node tests/loops.test.js                 # a loop that never ends stops at --timeout; strings, comments, lines stay
node tests/gate.test.js                  # a layer's method that never answers ends the script at --timeout; its own …Async stay
node tests/variants.test.js              # h.variant: short names and #ids, "true"/"false"; h.bN with a key

export FIGARO_TEST_FILE="<link to a draft of yours>"   # the live tests need the plugin running in it
venv/bin/python tests/live_exec.py       # the exec core against real Figma, ~15 s
venv/bin/python tests/live_cli.py        # the CLI commands against real Figma, ~30 s
venv/bin/python tests/live_stress.py 20  # the file queue under load, ~10 s
                                         # each live test takes its made-up agents off the window's board at the end

bash tools/install.sh                    # `figaro` in ~/.local/bin, the skill in ~/.claude/skills and ~/.agents/skills
bash tools/install.sh --uninstall        # remove them, only if they are ours
bash start-bridge.sh                     # (re)start the bridge in the background; log in /tmp/figaro-bridge-8788.log
bash start-bridge.sh --stop              # stop it
figaro reload -T "<link>"                # load a changed plugin/ into the running plugin, no re-run by hand
```

Tests run in parallel too, on a busy machine: a test waits for the state (`until`, `shows`, a fake plugin that
answers when the test lets it), not for a fixed pause or under a tight time limit; it takes a free port and a
folder of its own, writes nothing in the checkout, and leaves no process or file behind. The exception is
`tests/test_install_ps1.py`, which installs into the checkout's venv (`figaro.exe`); `--dist loadgroup` keeps
the tests that share that venv (`xdist_group("venv")`) on one worker.

On Windows, in PowerShell:

```powershell
python -m venv venv; venv\Scripts\pip install -r requirements-dev.txt
venv\Scripts\python -m pytest -q        # adds tests/test_install_ps1.py and a real start with start-bridge.ps1
powershell -ExecutionPolicy Bypass -File tools\install.ps1   # figaro.exe in %USERPROFILE%\.local\bin (put on PATH), junctions to the skill
powershell -ExecutionPolicy Bypass -File tools\install.ps1 -Uninstall
.\start-bridge.ps1 -Restart              # or -Stop; log in %TEMP%\figaro-bridge-8788.log
```

The bridge saves a fresh token to `~/.figaro/token-<port>` once its port is bound; every POST wants it in the
`X-Figaro-Token` header (`_guard`, which the `guard` middleware runs before every handler). `tests/conftest.py`
gives every test client the right one, and Figma's User-Agent (`FIGMA_UA`), which a socket with
`Origin: null` needs to count as the plugin; it points `FIGARO_TOKEN_FILE` at a temp file. A test of a check
removes the header from `client.session.headers`. Run a third-party script against a bridge with
`-H "X-Figaro-Token: $(cat ~/.figaro/token-8788)"`.

CI (`.github/workflows/tests.yml`) runs pytest on Linux and Windows with Python 3.9 and 3.14, the Node tests,
and both installers; nothing else tests Windows, so check the run after changing anything it touches. A push
that changes only `*.md` or `assets/` runs no tests. Keep a parametrized test's id short: on Windows pytest
puts it in the `PYTEST_CURRENT_TEST` variable, which takes at most 32767 characters.

A smoke test of the skill — a fresh Claude Code session that has only the skill and the command does a small
task in your draft:

```sh
T=$(mktemp -d) && bash tools/install.sh --bin $T/bin --skills $T/proj/.claude/skills && cd $T/proj && \
  PATH="$T/bin:$PATH" claude -p "<a small task with a link to your draft>" --setting-sources project,local \
  --max-turns 60 --allowedTools Bash Read Skill Glob Grep Write --output-format stream-json --verbose > $T/run.jsonl
```

`--setting-sources project,local` keeps a skill installed for your user (`~/.claude/skills/figaro`) from taking the
place of the one under test: `run.jsonl` names the skill's folder ("Base directory for this skill").

Then read `run.jsonl` (commands, errors, the final report) and clean up what it made in the draft.

## Where things are

- `figaro.py` — the CLI: commands, how replies are printed, `exec` flags (`-R`, `--checkpoint`,
  `--no-checkpoint`, `--lib`, `--shot`), `figaro wait` (polls `/status`, so it works with older bridges;
  `_pick_file` mirrors the bridge's `resolve_target`). `find` takes `page` (the page the designer has open) or
  `file` (every page: `h.find` of `figma.root` goes page by page, `h.ck()` between pages, 500 results, each with
  its `page` and `pageId`); `node_expr` refuses `file` for every other command (`refuse_file` for `rm`, `shot`),
  and `libs` takes it as its own argument.
  `find` and `tree` run as `quick` reads. `find` calls `h.findAsync` (falls back to `h.find` on an older plugin):
  a search without a type walks in 40 ms slices, with Figma's own `findAll` for each instance's inside (without it
  the search took twice as long), and puts `figma.skipInvisibleInstanceChildren` back before each
  pause, so another `--parallel` script or an undo that runs in it sees the old value; it is in `HELPER_READS`,
  so a script calling it is a read. `tree` sends `skipHidden` and `maxLines` (3000) to `h.dumpTree`; a root
  that is itself hidden inside an instance is walked without the skip (`hiddenInInstance`). What `tree` left out
  or cut goes through `print()`, to stderr: agents pipe the tree to `grep` and `head`.
  `find file` by `h.findAsync` keeps one slice from page to page and ends up to 0.7 s before the deadline with what
  it has (`inTime`, `slice.until`), a `⚠` line and exit code 0, or, with nothing found, fails with the same text:
  an agent reads `[]` as "not there". `h.find` of `figma.root` still fails there. It
  prints by the run's own `print`: `CURRENT_PRINT` is another script's when one ran in a pause.
- `cli_extras.py` — links in arguments, starting the bridge on demand, `inspect`, `shot`, `link`, `image`,
  `--lib`, `exec --shot`, `exec --image` (a file is checked here: format by its bytes, 4096 px, 30 MB), and
  `probe`: before the token goes anywhere, `GET /` must answer as the bridge (`"service": "figaro-bridge"`).
  Only a sure verdict is kept (`_verdicts`, which `tests/conftest.py` clears for every test): a port that
  hangs up or stays silent is asked again. `fetch` is the CLI's one HTTP call (http.client, which takes no
  proxy; `Unreached` is a connect or a send that failed). `inspect_text.py` — the text `inspect` prints.
  `variant_diff.py` — `inspect` of a component set: from the data `h.inspect` returns, the base variant, the
  axes and what the other variants change (the `variants` key of `--json`, and the text); the CLI makes a
  second read with the hidden layers when there are any.
- `bridge.py` — HTTP and WebSocket, routing to files (a file's scripts go to its first live window, and a
  later window of the same file waits until that one closes), the queue and lock per file, Origin/Host
  checks, the API token and the plugin socket's User-Agent (`_guard`; `figaro_token.py` is the path and the
  reader both sides share), the release check and the release the user skipped (the window's Skip,
  kept in `skipped-release` next to the token), `ERROR_HINTS`. A window says whether its tab is shown
  (`visible` in `hello`, then `{type: "visible"}`), which `/status` passes on and `find_hint` reads.
  A script that ran out of time and answers later is not dropped: `_remember_late` keeps its answer (`ENDED`, the
  latest per file, trimmed, `ENDED_KEEP` an hour), `/status` has it as the file's `ended`, `figaro wait` prints it
  once the script is over, and the next non-quick reply to the same `-A` name (calls without one share one name) carries one `notice` line (`_ended_notice`: never on a probe or a quick read, the CLI's own
  lookups print no notice; once a script has finished after it the account is dropped; `figaro wait` acks it with `GET /status?ack=<rid>&agent=<name>`). An older
  bridge sends no `ended`, and `figaro wait` then behaves as before.
- `snapshots.py` — `figaro snap` and `figaro diff`, lazy imported by `cli_extras.py`: the built-in quick
  script that reads a layer and everything in it (not into an instance: its component, properties and
  overrides), the snapshot files in `<STATE_DIR>/snapshots/<file key>/` (folders 0700, files 0600, at most 60 a
  file, gone after 90 days; `FIGARO_STATE_DIR` moves them), the comparison of two trees (`compare`: noise
  rules, tokens) and the text. A page's id or link is compared as `diff page` is: the first read only names the
  page. `figaro done` keeps the frames the agent changed: the bridge's answer to
  `POST /done` has `snap` `{fileKey, changed, removed}` (the Reviewer's `TRACK` ids before its check takes
  them, and the layers the agent's scripts removed), and `after_done` reads their top-level frames: at most
  `DONE_FRAMES`, none over `DONE_LAYERS` (2000; `snap` takes 20000), within `DONE_BUDGET`. The script sizes
  each frame first and reads the small ones first, and one that fails or runs out of time doesn't lose the
  others. Every instance inside an instance is recorded (`nestedOf`: main component, properties; they count
  to the layer limits), since Figma's overrides leave their swaps out, and behind a swap, where ids are new,
  layers pair by names (`_nested_pairs`). `diff` also reads each instance's main component and the instances
  in it (`own`, `ownNested`), so what a swap or a variant switch brings by itself is not told. A report of a
  made or copied page may name the page alone, or be cut short of its frames, so `snap` also has `pages`
  `{id: whole}` (the Reviewer's `WHOLE` and `MADE` kinds), and the script takes their top-level layers as
  changed ones, after those named (a `MADE` page with a named layer on it is left alone, as in the Reviewer).
  All of `done`'s share is within `DONE_WAIT`: one pass over each older snapshot's text
  (`holding`), then the read with what is left. A failure is one ⚠ line and `done` succeeds. A report lists 30
  changed layers per script (`plugin/code.js` `ITEMS_MAX`), so `snap` has `partial: true` after a report cut
  short of changed or removed layers, or a script that failed or ran out of time with changes, and `done` says
  that not everything was kept. An older bridge sends no `snap`.
- `bridge_board.py` — what every plugin window shows (the `board`: each file's agents — at work from their
  first script until five quiet minutes or `figaro done`, its note, a failed last script, the user's Stop —
  and recent changes; a read leaves a done or a Stop on show, and `figaro doctor`'s checks (`probe`) stay
  off it), its buttons (Stop for one agent, Update, Reload, Skip, a switch in the settings, ↻ there) and
  `POST /done`. `POST /forget {target?, agents: [name]}` takes agents off the board, and their lines in Recent,
  in every window at once; one with a script running stays. It is for tests that run under made-up names, and
  needs nothing of the window: an older bridge answers 404 and the live tests carry on (`live_file.forget`).
  A file turns red when Figma stops answering there: a script runs on `STUCK_AFTER` past its time (`stuck`), or its window closed
  mid-script (`lost`, kept `LOST_KEEP`; a window back within `LOST_GRACE` was a Hot reload).
  The ✕ on another file's island sends `close-file`: `close_file` tells every window of that file `close`, unless
  the file is busy (`busy_why`: an agent at work by the window's own measure, `ACTIVE_FOR` after its last script
  unless it is done or stopped; the Reviewer checking; anything running or waiting there) or a window of it lacks
  the `close` cap, and then answers the asking window `close-refused`. A window told to close is `closing` for
  `CLOSE_WAIT`: no script is routed to it and `/status` leaves it out (`bridge._open_plugins`), and its going
  is no `lost`. The board's `files[].closable` says every window of the file has `close`.
- `bridge_update.py` — the window's Update and Reload: waits until no file runs a script, moves the folder
  to the release and never past it (`git fetch --tags`, `git merge --ff-only vX.Y.Z`), reloads the plugins
  that run older code, restarts the bridge (`os.execv`; on Windows `start-bridge.ps1 -Restart`). Scripts sent
  during the pull or the restart get a 503 and run nothing; while it waits, they run, and it waits on. It
  refuses an update with the button off or no newer release known. A clone of the repository's old address
  (`bridge.MOVED_FROM`, which GitHub only redirects) gets the new one, `REPO`, before the fetch
  (`moved_origin`); other remotes, a fork's among them, stay.
- `bridge_settings.py` — the window's settings, the bridge's for every window and kept in `settings.json` next
  to the token: Sounds (until switched, `FIGARO_SOUNDS`), Show other files, Show recent changes (`recent`;
  off: the islands show no Recent list), Reviewer (`reviewer`; off: no Reviewer row, no check on `figaro done` in any file), Save versions as agents work (off: no automatic
  checkpoint, a label still saves one), Sign agents' comments (`sign`; off: `figaro comment` posts the text as it is). And what the settings show about the version: what is new (the newest
  release's notes from GitHub, else this version's from `CHANGELOG.md`, each item's first clause), the folder,
  when GitHub last answered (`bridge.CHECKED`; ↻ is `bridge.look_now`).
- `bridge_exec.py` — the bridge's side of exec: the fields it sends (`readOnly`, `checkpoint`, `checkpointAuto`, `importTimeout`, `quick`,
  `libs` — a library's code goes once, then its hash; `images` — base64 of the files `h.image` fills a layer
  with, in the body and the socket, never in an argument), when checkpoints are due, links as targets,
  `POST /undo`, `POST /reload`. `value_only` is the request's own and never goes to the plugin: the reply
  leaves out `result` when it only repeats `value` as text (a text the plugin sent itself, as for a script
  with no `return`, stays). The CLI sends it where it prints the text itself, never with `--raw`, and makes
  the text with `result_text.render`; an older bridge ignores the field and sends `result`, which the CLI
  then prints. Keep both ways working. `stream` is the request's own too: once the script's first `print()`
  lines come, the reply turns into NDJSON (`bridge.Live`: a `{"logs": [...]}` line per batch the plugin
  flushes, then the whole reply with its HTTP status in `status`); a caller that hangs up mid-stream leaves
  the script waited for and the file locked, as without it. `figaro exec` sends it unless `--raw`, prints the
  lines as they come (`cli_extras.streamed`) and leaves them out of the reply's `logs`; from an older bridge
  it gets plain JSON and prints them at the end.
- `bridge_comments.py` — Figma comments and the designer's Figma token. The token is in `figma-token` next to
  the API token (`figaro_token.figma_token_path`, mode 0600): never in `settings.json`, the board, a log or a
  reply — the board's `figma` has only its masked form and how a check goes. The window's Save sends it
  (`figma-token`) and the bridge checks it on the file's version history (REST, `API`; a fake server in the
  tests, none reaches Figma). `POST /comments` lists a file's open comments from REST (the newest 200 threads, oldest first,
  `cut` counting the older ones left out; `max` (1 to 1000) changes the 200 for one call, `since` keeps threads whose root
  or any reply is that new, a 400 for either that doesn't parse); without a token it
  answers 403 `needs_token` and puts the file's `ask` on the board (the island's callout; `ask-hide` is Not now,
  kept until the bridge restarts; a stored token Figma refuses with a 401, its answer to a bad token, sets the
  board's `figma.rejected`, which brings the ask back and shows the token block as refused; a 403 is a missing
  scope or a file the token's account can't open, and leaves the token as it is). With `comment: "<id>"` (a link to
  a comment ends in `#<id>`, `figma_links.Link.comment`) it answers with that one thread instead, the one the comment
  starts or replies in, resolved or not (`resolved`), and the id back in `comment`; a 404 with `missing` when the file
  has none. An older bridge ignores the field and lists the open ones: the CLI picks the thread out of them
  (`comments_text.pick`). `figaro comment --reply <link>` asks the same way for the comment that starts the thread, and
  sends the linked id as it is when the bridge can't say. A file key from the plugin's `hello` is checked like a
  link's before it goes in a REST path. `POST /comment` writes there: a new comment on a layer (`client_meta`
  with `node_id` and `node_offset`), a reply (`comment_id`; a reply to a reply is Figma's 400), a reaction (a
  shortcode only), or deleting a comment Figaro posted (their ids are kept in `posted-comments.json` next to the
  token; Figma would let the token delete any of the designer's). With the settings' `sign` on, a new comment and a
  reply start with `SIGN`, `[AI agent]`. A comment id is checked (digits) before it goes in a REST path. Figma takes
  a pin on any id, one the file doesn't have too, so the CLI looks the layer up in the plugin first and pins the
  comment to its top-level layer (right on the page or in a section) at the layer's point: a pin on a layer inside
  an instance (`I…;…`) is Figma's 400 "Comment couldn't be saved", which the bridge spares the agent. Figma has no
  way to resolve a comment. A token without `file_comments:write` gets a 403 on a write (`needs_write`), which
  leaves it as it is.
  `comments_text.py` is the CLI's side: the quick scripts that find each pin's layer and the layer a new comment
  goes on, and the text they print. A new route or field of the board needs the older
  window/bridge cases of "Rules" kept.
- `bridge_library.py` — `POST /library {file}`: the published component sets, components and styles of a file (a
  link or a file key, checked before it goes in a REST path), from REST with the designer's token
  (`bridge_comments` has the token, the client and `FigmaError`), trimmed, with each variant under its set
  (`join`: the docs don't say what `containing_frame` holds for a variant, so a node id or a name is read).
  `published(key, token)` is the REST part for other callers. It needs no plugin and no file. A 401 marks the
  token refused; a missing scope and a 403 don't; Figma's 404 is answered with a 409, as 404 means an older
  bridge. `catalog.py` is the CLI's side of `figaro ds`, lazy imported by `cli_extras.py`: the catalogue kept
  in `<STATE_DIR>/libraries/<file key>.json` (folder 0700, file 0600, `FRESH` a day; its mtime is when it
  was last used, and one unused for `KEEP_DAYS` goes when another is saved; a file that publishes nothing is
  not kept), the search (the name of a True/False axis picks its True variant; an axis nobody asked about is
  preferred False) and the text. `ds` takes its flags anywhere among its words (`main` joins what argparse
  leaves over).
  `POST /library/keys {components, styles}` asks Figma which file single published keys are from (40 at most;
  404 is `gone`, published no more; 403 is `closed`, a file the account can't open; a refusal of the scope, the
  token or the limit ends the asking, `stopped`; a request with no answer at all is made once more, and at most
  `KEYS_AT_ONCE` go at a time). Its `files`, and `POST /library` for a file that isn't open, get their names from
  `GET /v1/files/:key/meta` (the scope `file_metadata:read`), best effort: it never fails a reply.
- `library_report.py` — `figaro libs`, lazy imported by `cli_extras.py`: two read-only quick scripts (the
  layers' components, styles and variables, with a layer limit, a time budget and a limit on the library
  request; `--publish`, the publish status of the file's own things, whose page reading takes at most half of
  the time) and the text. An instance is read by its main component, its overrides and the nested instances
  swapped in it (`own` of the main components tells a swap from what the component holds, which is the
  library's and isn't counted, as a variable bound by a library's style isn't); of what is put into a slot
  only the instances are found, as any nested instance, and its other layers aren't read. A local main
  component is walked once, wherever it is. Variables are placed by their collection's key among
  `figma.teamLibrary`'s (a file may hold one collection under several ids, and under its old name);
  components and styles by the catalogues (one the report leans on counts as used) and
  `POST /library/keys`, whose answers `catalog.py` keeps, with the files' names, in `libraries/_keys.json`
  ("gone" is asked again after a day, a file key only with what is left of the 40; "closed" is asked every
  run, after all the others, as the next token may open the file, and is shown as closed when it isn't
  asked). Two versions of one thing, under ids of their own, are one by key.
  Listed to check, not as problems (`CHECK`): what is from a library that isn't among
  `figma.teamLibrary`'s names, as that list has only libraries with variables (told apart by the name Figma
  gave the library's file within a day, never by an older one or one read off a link), and, a line a kind,
  unpublished components and styles and foreign collections named `.` or `_`. A layer counts once in a line,
  however many of its things it uses (`ids`, a number per layer). Nothing is ever published, and nothing is
  imported.
- `bridge_review.py` — the Reviewer, a built-in agent in each file's Agents (`board.files[].reviewer`, only
  with the settings' Reviewer on). Its switch is per file, kept by file key in `reviewer.json` next to the token,
  off by default. `bridge_board.finished` hands it the layers a script changed (`track`: the ids of `changes.top`
  and the `+` and `~` items, per agent, and which of them are pages the agent made); `figaro done` (`POST /done`)
  then runs `h.audit` on the top-most ones that still exist in a read-only built-in script through the file's
  queue (`board: False`, `quick`; the code is ours and only the layer ids are put in it), and answers with
  `review`. A page hides none of the layers on it. The reports name what the agent changed, so that is what is
  checked, but a page the agent made brings all its top-level layers too, after the named ones, where the reports
  may not name what is on it: one was cut (`more`) with or after the page's making, the report of its making has
  no made layer (a copied page is reported alone), or no named layer lies on it (so a script that copies a page
  and makes a layer of its own on the copy leaves the copied ones out). The plugin lists made pages first in
  `top`, past its cap. A page only renamed or recoloured (`~`) is never one of them. A check that audited none of
  the layers, or couldn't read such a page, is a failed one, never all good. When `ROOTS_MAX` left some top-most
  layers out, the answer, the row and Recent count only the audited ones. Its notes wait for the designer; the
  window's `reviewer`, `review-answer` (with the notes' `at`, so an answer to replaced notes is ignored) and the row's Stop (`stop` with agent `reviewer`) come through
  `bridge_board.handle`. `POST /notes` hands the designer's answer to the agent once (long-poll, `HOLD` per
  call); after `EXPIRE` the notes show `expired`, and a later answer still reaches `figaro notes`.
  A note is one per rule: its `text` sums up the rule's lines when they differed, and `details` (`[{text, layers: [ids]}]`,
  `detailsMore` when cut) keep each original line with its layers, and `names` (`{id: {name, type}}`) the name and type
  of each of those layers the check could read, on the board and in `/notes` (which adds `links`, a link per id the details name). The ids
  stay plain in `details`, as the 1.8.0 window reads them; a 1.8.0 bridge sends no `names`, and the id is printed alone.
  The window shows the summary and the chips; Copy for chat (`reviewerText`) and
  `review_text.py`, the CLI's side (the text `figaro notes` prints), list each line under its summary.
  A layer's On purpose (`review-intentional`, with the notes' `at` and `layers`: ids of the note's layers) marks the
  note's rule on those layers; without `layers` (an older window, or All on purpose) it marks all the ids the check
  gave, up to 30 per line of `h.audit`. A note with layers left stays, its text and lines following them
  (`_refresh`, from the check's own answer kept in `ASKING`), and its ticks too; marking the last ones is marking
  the note. A layer shown only as `+N` is marked with All on purpose. The marks are kept in
  `reviewer-intentional.json` next to the token, by file key; the check then leaves them out (`_unmarked`), and a
  note with none left leaves the ones waiting (none left at all: the answer is all fine). The agent's answer lists the round's marks (`marked`). The board's `reviewer.intentional` counts the
  file's marked layers, each once however many rules mark it, and the row's Clear asks "Clear marks on N layers? No / Yes" in the row (no native `confirm()`; No, or the row going away, puts it back), and Yes (`review-unmark`) forgets them. A window shows On purpose only when
  the board has `intentional`, so an older bridge shows none; an older window ignores the key.
- `bridge_idle.py` — the bridge exits after `--idle-exit` with no plugins and no requests; on any exit it
  closes the plugins' connections at once.
- `figma_links.py` — Figma links: the file key and node id in a link, links to layers for reports.
- `result_text.py` — the text of a script's value, `render`: a string as it is, a boolean as true or false,
  anything else as JSON, indented up to 1 MB and compact past it. The bridge's `result` and the CLI's print
  come from it; it imports only `json`, so the CLI loads it without the bridge.
- `plugin/` — `manifest.json`, `code.js` (the `HELPERS` object behind `h.*`, running scripts with a deadline,
  a guard in every loop's head that ends it there and marked calls of layers' methods (`guardLoops`), change tracking and whose change it was
  (`codeMayWrite`), undo, selecting a layer from the window, the window's size and place (`fitWindow`), and
  its view, which a file keeps on this computer (`keepView`, `clientStorage`), and `close`, the ✕'s
  `figma.closePlugin()`),
  `ui.html` (the window: one island per file where Figaro runs, in a list that scrolls, and under them a line
  that is always there: the version, with Update, Reload or a failure's "!" by it, and ⚙ Settings and ⤡
  Minimize. The settings take the islands' place (`settingsView`, `versionCard`); minimized, the window is
  one card, 240 px wide, or 70 px held (`miniView`). `glide` moves from one view to another); the Reviewer's row, its switch and its notes callout are `reviewerRow` and `reviewerAsk`, shown only when the file's board entry has `reviewer` and `settings.reviewer` isn't off;
  the ✕ that closes Figaro in a file is `xButton` in `row`, on a file the board calls `closable` (this file's
  window closes itself, another's through `close-file`), with its hint `#xtip` (`xTip`) on the page and a spinner
  while it closes (`going`, kept by file until the island has gone). The island under the pointer is the
  window's state, `over`, drawn into the markup (`pointing`, from the pointer's moves): a redrawn row isn't
  `:hover` until the pointer moves, so CSS alone blinked the ✕ out for the frames an island opened or closed).
- `skill/figaro/` — `SKILL.md` (the loop, the commands, safety, house rules) and `references/`:
  `helpers.md`, `craft.md`, `pitfalls.md`. The recipes in them were checked against real Figma.
- `tools/install.sh` — the command and the skill's links (`~/.claude/skills`, `~/.agents/skills`); never
  overwrites what it didn't make. `tools/install.ps1` does the same on Windows: `figaro.exe` is the launcher
  pip makes in the venv from `pyproject.toml` (an editable install, used for nothing else), copied to the bin
  folder — an .exe, because a .cmd file would hand Figma links to cmd.exe, which cuts them at `&`. The skill
  links are junctions, which need no admin rights.
  `start-bridge.sh` / `start-bridge.ps1` — start and stop the bridge (tmux or nohup; per-port session, log
  and pid file). tmux starts a session's command with its server's environment, so `start-bridge.sh` hands
  the `FIGARO_*` settings to the bridge by name.
- `tests/` — pytest (`test_*.py`), Node (`*.test.js`), live (`live_*.py`, with `live_file.py`), and
  `plugin_fingerprint.json`.
- `assets/banner.svg` — the README's banner, drawn by `assets/banner.py` (run it after changing the
  letters or the colours).
- `assets/hero.png` — the README's picture: the plugin's real window (`plugin/ui.html` with a made-up board)
  and notes pointing at it, shot at 2x; its corners match the banner's. It leaves out the window's last line,
  the version, so a release needs no new picture. Redo it when the window changes.

## Rules

- **`main` is what people install.** A new clone and a manual `git pull` take its tip, so no change goes
  there straight away: it lives in a branch of its own (push it, CI tests every branch), another agent reviews
  it in a fresh session, and it reaches `main` as a fast-forward once the maintainer approves, usually with a
  release. No squash: commits keep their authors.
- **Changed a command, a helper or a behaviour — update the skill in the same commit.** `tests/test_install.py`
  checks that the skill names every CLI command. The installed skill is a symlink to `skill/figaro/`, so an
  uncommitted edit there is live in every agent's session at once: don't leave it half done. The README too:
  its list of commands names every command, and its Settings table has a row for every switch of the window's
  settings (`tests/test_readme.py`).
- **The skill is for any agent.** Claude Code, Codex, Cursor and others read the same `SKILL.md`, so it names
  no agent's own tools: "open the PNG", not "open it with Read".
- **Any change to `plugin/code.js` or `plugin/ui.html`** → bump `PLUGIN_VERSION` in `plugin/code.js` (date
  and counter, `2026-10-08.1`) and add its line to `tests/plugin_fingerprint.json` — the failing
  `pytest tests/test_plugin_version.py` prints it. Without that the bridge can't tell that Figma runs an
  older plugin. A changed `manifest.json` reaches Figma no sooner than the plugin's next run from its menu:
  Hot reload and `figaro reload` keep the one it started with. For a new list of `permissions` that run was
  enough (checked live); for other fields, import it again.
- **Before a release that changes `plugin/`, start the plugin from Figma's menu once.** Figma reads the text of
  `code.js` and `ui.html` before it runs them and refuses `import` or `eval` with a bracket or a comment right
  after it, and HTML comments, in strings, comments and regular expressions too ("possible import expression
  rejected"). `figaro reload` goes round that check: 1.17.0 passed every live test that way and didn't start for
  anyone. `tests/test_plugin_version.py` looks for the same patterns.
- **A window and a bridge of different releases meet during an update by hand** (`git pull`, then a re-run of
  the plugin or a restart of the bridge). Builds from before 1.0.0 need nothing, but the 1.0.0 window and
  bridge have no `board`: keep the bridge's `update`, `outdated` and `peers` messages, the window's view
  without a board, and `figaro done`'s answer to a 404. A window before 1.5.0 reads the board's `sounds`, not
  `settings`; a 1.5.0 window with an older bridge has no `settings` and can't switch them. A window with the
  Show recent changes switch and a bridge without `settings.recent` shows no such switch, and Recent stays; an
  older window ignores the field. The Reviewer works alike: a window sees no row when `settings` has no
  `reviewer`. The Reviewer agent (`board.files[].reviewer`, the window's `reviewer` and `review-answer`) works
  alike: an older window ignores the key, so it shows no row and nobody turns the Reviewer on; a new window with
  an older bridge gets no key and shows no row. `figaro done`'s `review` is optional. On purpose works alike: a
  window shows it, and Clear, only when the board's `reviewer` has a number in `intentional`, so a new window
  with an older bridge sends no `review-intentional` or `review-unmark`; an older window ignores the key, and
  the marks it can't show still keep their layers off the notes. The answer's `marked` is optional too.
  Whether the tab is shown likewise: an older window sends no `visible`, so `/status` has none and `doctor`
  and the hints read as before; an older bridge ignores a new window's `visible` and its message.
  Sign agents' comments likewise: a window shows the switch only when `settings` has `sign`. An ask's
  `what: "write"` makes a window say "wants to post comments"; an older window says "read" all the same.
  The ✕ on an island likewise: a window shows it only on a file the board calls `closable`, so a new window
  with an older bridge shows none; an older window ignores the key, and its own file is never `closable`, as
  its build has no `close` cap and would ignore the bridge's `close`.
- **`plugin/ui.html` passes the exec fields to the sandbox by name.** A new field in
  `bridge_exec.exec_fields` must be added there too, or it never arrives; `tests/test_exec.py` catches it.
- **The plugin never writes to the document.** The document id is `figma.fileKey`, which a development
  plugin gets thanks to `"enablePrivatePluginApi": true`; `tests/plugin.test.js` checks that nothing calls
  `setPluginData` on the file. Figaro runs in shared libraries too.
- **`quick` is for the CLI's built-in readers only.** The plugin doesn't track what a quick script changes,
  so code from outside must never run as `quick`. A normal exec, with or without `-R`, is safe: when its code
  only reads it answers as soon as it ends, and only a script that may write waits ~150 ms for Figma's report.
- **The CLI loads on every call, so keep its imports light.** A module that only some command needs
  (`subprocess`, `tempfile`, `http.client`, the text of `inspect`, `comments`, `notes`) is imported inside the
  function that uses it, not at the top of `figaro.py` or `cli_extras.py`; `tests/test_cli.py` checks that `-h`
  and a call to the bridge load no `subprocess`, `tempfile` or `urllib`.
- **Python 3.9** — the `python3` of Apple's Command Line Tools, what a Mac without Homebrew runs. No `match`,
  no `zip(strict=…)`, no nested same-kind quotes inside f-strings (3.12+); `X | None` only in annotations of
  modules with `from __future__ import annotations`. The 3.9 run in Commands checks it.
- **`start-bridge.ps1` and `tools/install.ps1` stay pure ASCII:** Windows PowerShell 5.1 reads a BOM-less
  script as ANSI (`tests/test_launch.py` checks). In them, don't redirect a program's stderr while
  `$ErrorActionPreference` is `Stop`: 5.1 turns it into an error that stops the script.
- **Experiment only in a draft of your own.** Figma has one Cmd+Z for the whole file, and a script can touch
  hundreds of layers. The live tests take the file from `FIGARO_TEST_FILE`.
- **Never stop the bridge with `lsof -ti tcp:8788 | xargs kill`:** that list includes Figma itself, which
  holds a connection to the bridge. Find the listener (`lsof -nP -iTCP:8788 -sTCP:LISTEN`), check that it is
  `bridge.py`, and stop only that PID — or `bash start-bridge.sh --stop`.
- **Code from other projects:** MIT code may be reused with its copyright line kept. Figma's official skills
  have no license — take ideas from them, not text.

## Releasing

Which number grows: a release with something new is a minor (1.6.0), one with fixes only a patch (1.6.1).
The major stays 1 for as long as scripts, agents and the bridge's API written for 1.x keep working, however
many releases that takes: after 1.9.0 comes 1.10.0 (the bridge compares the numbers, not the text,
`parse_version`). A 2.0.0 would mean that something agents rely on stops working.

1. Move the notes under `## [Unreleased]` in `CHANGELOG.md` to a new `## [X.Y.Z] — YYYY-MM-DD` section.
2. Set `VERSION` in `bridge.py` and `version` in `pyproject.toml` to `X.Y.Z` (`tests/test_bridge.py` checks
   both against the changelog).
3. Commit that as the last commit of the release's branch. Once the maintainer approves it, fast-forward
   `main` to the branch (`git merge --ff-only <branch>` on `main`), then tag and push:
   `git tag vX.Y.Z && git push origin main vX.Y.Z`.
4. Publish the release on GitHub with its changelog section as the notes, each bullet on one line (release
   notes turn every line break into a break on the page):

   ```sh
   awk '/^## \[X.Y.Z\]/ {f = 1; next} /^## \[/ {f = 0} f' CHANGELOG.md | perl -0pe 's/\n +(?=[^\s-])/ /g' |
     gh release create vX.Y.Z --title "Figaro X.Y.Z" --notes-file -
   ```

Every six hours a running bridge reads this repository's `vX.Y.Z` tags from GitHub (`REPO` in `bridge.py`)
and, when there is a newer one, the plugin's window offers **Update to X.Y.Z** on its last line: it installs
that tag, not the tip of `main`, and restarts the bridge and the plugins (`bridge_update.py`), so a published
tag must never move. A private repository answers 404, and the check stays silent. `FIGARO_NO_UPDATE_CHECK=1`
skips the check; `FIGARO_UPDATE_BUTTON=off` keeps it, and the window only links to the new release: the board
sends it as `release` instead of `update`, and the bridge refuses `update-now` (`bridge.update_allowed()`).

## Figma facts that cost time

- **`hiddenFromPublishing` is true on every remote copy** of a variable collection and of a variable, those of
  an enabled library's published ones too (checked live), so it says nothing about a library's: only a `.` or
  `_` name does. `libs --publish` reads it on the file's own, where it means what it says.
- **`instance.overrides` leaves out a nested instance's swap and variant switch** (by `setProperties`,
  `swapComponent` or the outer instance's swap property): only its `mainComponent` and properties change, so a
  card with another icon inside lists no override at all. A nested TEXT or BOOLEAN property is listed, as
  `componentProperties` on the nested instance. A swapped instance keeps its id (`I<instance>;<layer>`); the
  layers inside it get new ids, and their overrides come along under those. So `snapshots.py` records every
  nested instance's component and properties.
- **A library component's layers can't be found by the id after the `;`** of an instance's layer: it is the
  id in the library's file. The component from `getMainComponentAsync()` has local ids, and the layer is the
  one at the same index path in it (checked live), which `snapshots.py` takes only when types, names and
  nested components match.
- **`figma.skipInvisibleInstanceChildren` stays as a script left it**, for the next scripts too. While it is
  on, a hidden layer inside an instance can't be read at all, not even its `name` (`The node (instance
  sublayer or table cell) with id … does not exist`, checked live). The read script of `snapshots.py` turns it
  off for its whole run and puts it back.
- **The plugin's window connects with `Origin: null`** and a User-Agent that names the app (Electron):
  `Figma/<version>`, `FigmaBeta/` and `FigmaGov/` in those builds, `figma-linux/<version>` in lowercase in
  figma-linux. A web page can make its Origin "null" (a sandboxed iframe) but can't change its User-Agent,
  so the bridge takes a plugin socket only with both (`FIGMA_APP`). Another plugin running in Figma has
  both, if its manifest lets it reach `localhost`: it can still pose as Figaro's window.
- **Hot reload.** With Figma's *Plugins → Development → Hot reload plugin* on, any write to `plugin/code.js`
  or `ui.html` (even `touch`) restarts the plugin in every file within a second. A running script is cut off
  ("plugin disconnected mid-request") and `undo` forgets everything. Don't touch `plugin/` while agents work.
- **The window is 320 px wide (minimized 240, or 70, the narrowest Figma allows) and as tall as its islands
  and its last line**, and it stays on Figma's canvas:
  `ui.html` measures itself, and `code.js` (`fitWindow`) finds the canvas's edges from `figma.ui.getPosition()`
  and `figma.viewport`, calls `figma.ui.resize` and, when there is no room under the window, moves it up with
  `figma.ui.reposition`, given canvas coordinates; it comes back down as the window gets shorter, never past
  where the user put it, and what the user left below the canvas's bottom edge stays there. Only a window
  taller than the canvas is cut short, and its islands scroll. `getPosition` gives the window's corner both in
  window space and on the canvas, so together with `viewport.bounds` they say where the canvas starts (window
  space starts under Figma's tabs, at its window's left edge); the corner is the top of `FIGMA_HEADER` (40 px),
  Figma's header with the line under it. It reads a move at once, `getPosition` sees a `reposition` at once,
  and the window stays where it was put, between canvas units too (all checked live). But `getPosition` gives
  the corner in whole pixels and on the canvas in whole canvas units, 2.8 px at 280 %, so where the canvas
  starts comes out a little different from each place of the window: `canvasEdges` narrows a range for it over
  every look (`narrow`), and `moveTo` reads the window back right after a move, which pins it to a pixel. Taken
  from one look, it made a window held at the canvas's bottom move a pixel back and forth every second, and
  sideways at a large zoom. Figma has no event for a moved window or a resized canvas, so the window asks again
  every second, and a window that isn't where the sandbox put it was moved by the user. An island that opens or
  closes drives the window frame by frame (`drive` in `ui.html`): every frame it asks for the next height along
  the island's curve, and the fold takes the height Figma has given the window by then, as Figma moves and
  sizes the window a frame or two after it is asked. An open island's row sticks to the top only because
  `.island` has `overflow: clip`: `hidden` would make it a scroll container. Minimized or restored, the window
  keeps its bottom right corner (`corner`), so Minimize and Restore stay under the pointer.
  The header above the window (icon, title, close button) is Figma's: a plugin can put nothing there but the
  title, "Figaro Relay", which `figma.showUI` sets and only a new `showUI` changes, restarting the window. The
  menu shows the manifest's name, "Figaro".
- **Figma's theme reaches the window** through `themeColors: true`: Figma sets the `--figma-color-*` variables
  and marks `<html>` `figma-light` or `figma-dark`. The islands take their colours from the `--is-*` tokens in
  `ui.html`, which `html.figma-light` redefines: black islands in the dark theme, white ones with a hairline
  edge on a grey-blue ground in the light one.
- **Motion in the window costs Figma a frame of its whole window on every refresh of the screen.** While a
  CSS animation runs, `steps()` ones too, Figma draws the window anew at the display's rate: on a 75 Hz
  display in a 5K HiDPI mode the grid's old smooth wave took ~32 % of a core over the keep-awake tone, ~4 ms
  of CPU a frame, for as long as an agent was at work (measured live). So what moves while agents work steps on
  the window's own timer (`spinStep`, 8 a second, the clocks on the same beat), and a clock's text is written
  only when it changes. A step costs Figma more than an animation's frame, ~14 ms of CPU, most of it drawing
  the window: the steps took ~11 % of a core in the same window. A step changes only one attribute,
  `<html data-spin>`, and the grids' rules light their cells: nine variables set on `<html>` itself restyled
  every element of the window, under a millisecond more a step in Chromium out of Figma (the live numbers are
  from before that change). A transition that ends, as an island's opening, costs only its own frames.
- **The keep-awake tone.** While scripts run, the window plays an inaudible tone (20 Hz, −66 dBFS); without it
  Chromium throttles a background Figma to up to a minute per step. Meanwhile macOS doesn't sleep
  (`pmset -g assertions` shows Figma "Playing audio"). The tone stops a minute after the last script ends
  (a script whose answer never comes, after its `--timeout` and that minute) or ~2 s after the bridge
  goes away — that is why the bridge closes the plugins' connections on exit (`bridge_idle.close_plugins`).
- **The window's sounds** (`CUES` in `ui.html`) play in an AudioContext of their own, apart from the tone's,
  and it sleeps 3 s after the last one, or after the pointer goes still. Waking it takes the system tens of ms
  to a few hundred (Windows the longest), and the click that asks for it goes on drawing meanwhile: a cue that
  waited for it came as the island opened, not as it was clicked. So the pointer moving or pressing in the
  window wakes it (`wakeCues`), and a cue later than `CUE_LATE_MS` is dropped. The Sounds switch (`FIGARO_SOUNDS` until it is switched) reaches the
  window as the board's `settings.sounds` and silences them, never the tone.
- **A script runs on Figma's main thread.** A loop that never yields freezes Figma, and nothing gets in while
  it runs: not the bridge's abort, not Stop in the window. So `compileScript` and `compileLib` put a guard in
  the head of every `while`, `do … while` and `for (;;)` loop (`guardLoops`, found on `codeMask`: strings,
  comments and a template's text stay as they are, and no line moves); it throws at the script's deadline.
  `for … of` and `for … in` aren't guarded: a long one needs `h.ck()`. In a WASM build of QuickJS a guard
  costs ~25 ns a round (1e6 rounds of an empty loop: 73 ms, guarded 98 ms).
- **A script that changed nothing and worked over `HEAVY_MS` (5 s) with a layer search in its code gets a notice**
  (`heavySearch`): the time its calls to Figma waited (`makeGate`'s `worked`) is left out, and so are
  `quick` runs, scripts with a timer of their own and those another script ran beside. A search by `h.findAsync`
  alone earns none: it is what the notice advises.
- **A layer on no page.** Figma keeps a deleted main component or component set while instances use it and
  returns it by id with `parent: null`. `h.node`, `h.resolve` and the script's `getNodeByIdAsync` print a
  warning once per id per run (`warnNoPage`), `inspect` has `noPage: true`, and `remove()` fails with
  `Removing this node is not allowed` (a hint). A new layer from `figma.create*()` lands on the page the
  designer has open, so combining it into a parent on another page fails (a hint); the fix is
  `parent.appendChild`, never switching the designer's page. A layer made a moment ago by Figma's MCP or
  another person reaches Figma Desktop by sync: the "no such node" texts say to wait a few seconds.
- **`getNodeByIdAsync` for a layer inside an instance** (`I2:1068;2:1041`) once hung for 10 s ("Unable to
  establish connection") while `figma.getNodeById` found it. So `h.node` and the script's
  `figma.getNodeByIdAsync` ask synchronously first (`nodeHere`).
- **A Figma call that never answers ends at the deadline.** Every `*Async` call through the script's `figma`
  races `makeGate`: on `--timeout` or abort the script fails with "did not answer before --timeout ran out",
  and the bridge waits `GATE_GRACE` (1 s) more, so the agent gets that error rather than a 504 and the file
  isn't blocked. The helpers that import by key (`h.importComp`, `h.importVar`, and `h.var_`, `h.bF`, `h.bS`,
  `h.bN` with a key) call through it too (`figmaOf`). A library call (import by key, `figma.teamLibrary`)
  has its own, shorter limit:
  `--import-timeout`, `IMPORT_LIMIT_MS` = 20 s in `plugin/code.js` (30 s for `icomp`'s default, `figaro.py`).
  Without a given limit, after one call of a kind (component and set; style; variable; `teamLibrary`) hit
  it, the script's next ones of that kind get `IMPORT_SHORT_MS` (4 s) until one answers; once a call given up
  on answers after all, the kind is slow, not hung, and nothing of it is cut short again in that script.
  `figma.teamLibrary` and import by key are the usual culprits.
- **A layer's method can hang too** (`getDevResourcesAsync`, three times on 2026-12-22: the file stayed red
  until a reload). It asks Figma's server, so on a hidden tab it waits as an import does: left pending for 2.5
  minutes, it answered (a 403) 2 s after the tab was shown, together with five imports (checked live). A layer's
  methods are non-writable and non-configurable on a
  prototype per layer type, whose own prototype is `Object.prototype`, which takes new properties; a proxy
  round a layer would break identity, and Figma's methods refuse it as an argument (checked live). So
  `compileScript` and `compileLib` rewrite `x.exportAsync(a)` to `x.exportAsync⁠(CALL, a)` (`markCalls`, in the
  same pass as the loop guards), only for the names in `METHODS`: the async methods of layers, styles,
  variables and collections, from the typings and from a frame in Figma. The marked name ends in two
  zero-width joiners (`MARK`) and is a getter on `Object.prototype`: a Figma method (non-writable,
  non-configurable) comes out going through the run's gate (`hold`), anything else as it was. A script's
  object that doesn't inherit `Object.prototype`, or a Proxy that goes by name, meets the marked name if it
  is one of `METHODS`. `unmark` takes the joiners off a reply's value, logs and errors, and each `catch (e)` of
  a script with a marked call hands `e` to it, as the engine's TypeError quotes the name (a `.catch(…)`
  handler still sees them).
  Past the deadline, or from the abort on, a held call never settles, in flight or new: the part of the script
  that stands at it goes no further, and no `catch`, `finally` or write after it there runs (with a rejecting
  promise, a `try` round `getMainComponentAsync` removed 16 instances of 20 that had one). The run is ended
  from outside with that call's error and the file is free; `figma.skipInvisibleInstanceChildren` is put back,
  as the script's `finally` won't. That stops only what stands at such a call. Another branch of the script (a
  loop with its own timer next to it in a `Promise.all`, or the rest of a script that didn't await the call)
  can still write directly (`node.remove()`, `node.fills = …`) after the run was ended, in a file that is free
  by then; `h.ck()`, `figma.*` calls and layers' methods refuse it, as after Stop. A quick run is different: a
  built-in reader only reads and keeps what it has read so far, so there the call fails at the deadline as a
  `figma.*` one does, and the reader's `catch` runs. So a `catch` round a layer's method in a reader, or in a
  helper one calls, must end in `h.ck()` or rethrow what `stopped(e)` says. The script's own `figma.*` calls
  still fail where it can catch them. Helpers call layers' methods through `layerCall`. A call the rewriting
  can't see (`f.call(node)`, `node["x"]()`) isn't timed and keeps the file: given up on, the script could wake
  and write under the next caller, and its text doesn't say for sure that it won't.
- **The helpers that import by key fall back to the open page** (`importOrCopy`, `figaro icomp` too through
  `h.importComp`): only when the import hit its limit, a look through the page's layers (`COPY_LAYERS`,
  `COPY_MS`, ending before the script's deadline) for a component or a variable with that key, with a `⚠`
  line. The page is walked once a script (`walkPage`): what it found is kept by key, and a walk that ran out
  of time isn't repeated. A key that got a copy gets it again without importing. Plain `figma.import…` throws.
- **Figma loads from a library only while the file's tab is on the screen.** Checked live on 2026-12-22: 7
  published components and styles never imported before were left pending in each of two files with Figma behind
  other apps, and nothing came for six minutes; 2–3 s after the designer brought Figma to the front, all 7 came in
  the file whose tab was on the screen, with nothing else touched, and the other file's went on waiting. A hidden
  tab's import waits, isn't lost, finishes about 2 s after the tab is shown, and changes no layer.
  - What the session has loaded before answers from a cache in 10–40 ms, hidden or not: an import of what the
    page uses says nothing about new ones, and the list of libraries answers too. So `figaro doctor` imports
    nothing and tells whether the tab is hidden.
  - An import of a style also puts a copy of its newest version in the file, reported as a change of "styles";
    layers keep the version they had.
  - The plugin's window says its `document.visibilityState` (`hello`, then a `visible` message on a change), and
    `/status` has it as the file's `visible`, absent for an older window. The plugin's iframe sees the
    state of Figma's tab (checked live: false behind other apps, true within a second of the tab being shown). The
    hint of a library call that hit its limit is certain when it is `false`, and names the likely cause otherwise.
  - The hangs seen earlier (25 to 420 s on 2026-11-28; in one file and not in another on 2026-12-08) fit this,
    though the tab wasn't checked then.
  - A key no enabled library publishes can hang instead of failing. Figma rejects a refused key with a plain
    string, not an `Error`: `e.message` is undefined.
  - `getMainComponentAsync()` of an instance answers on a hidden tab, and `createInstance()` of what it returns
    works.
- **`documentchange` doesn't say who made a change**, only `origin` LOCAL or REMOTE: Figma's own updates
  (instances on a page that a script loads for the first time in a large file) and the user's edits during
  a script come as the script's, though they aren't its undo step — and the Plugin API has no redo. So the
  plugin reads the script's code (`codeMayWrite`): while only code that reads runs, local changes count as
  made in Figma itself — no rollback, no step for `undo`. Such a script answers the moment it ends, with no
  wait for the batch: what Figma updates after it (in a large file, hundreds of instances, reported
  ~100 ms later) counts as outside any run. A script that may write, started inside that window (`afterRead`:
  until the first batch after the last read, or `FLUSH_MS` after it; `AFTER_READ_MAX` at most), waits for it,
  or it would take that batch as its own — in its report, `-R` rollback and step for `undo`. A `--parallel`
  read that ends while it waits makes its report `shared`, as scripts that overlap do. A first undo that touches none of the script's
  layers took back someone else's step: the answer asks for Cmd+Shift+Z. The code is read as for -R with its
  `--lib` files too (`writesOf`, `libSource`: the code that came with the call, or the one `LIBS` kept by hash;
  a lib the plugin has no code of counts as a write). `ownSlot` also accepts a lookup in the script's own
  object whose every value is its own data (`families`: `vars[k].n` after `vars[k] = vars[k] || { n: 0 }`,
  `e.count` after `const e = acc[k] || { … }`); a parameter's slots (`o[0]++`) still count as a write. A -R
  run that may write and whose changes are all `x`, `y`, `width`, `height`, `relativeTransform` on layers in
  auto layout, with no layout in the code (`figmaRelayout`, `writesLayout`), is Figma's: a notice, no
  rollback. Before any rollback `designerActive` looks for the designer: `selectionchange` or
  `currentpagechange` fired during the run (listeners per run, started right before the code runs, after the
  checkpoint and the variable snapshot; `selectionchange` counts only when the selection holds a layer that was
  not selected at the start; the code doesn't set the selection or the page) or a changed layer in the
  selection when the code never reads it (`READS_SELECTION`); then nothing is rolled back, the edits become
  a step of their own and the run is kept in HISTORY for `figaro undo`.
- **`documentchange` doesn't see variables:** `-R` can't roll their changes back, and `undo` refuses after a
  script that may have changed them. For code that names a variable edit (`VARIABLE_ONLY`) the plugin reads
  the local variables before and after (`variableSnapshot`, `compareVariables`; ≤ 4000 of them, and a
  list that takes over `VARIABLES_LIMIT_MS` is skipped with a notice, never waited for: the first read gets at most a quarter of the script's time,
  the last one what is left to the deadline plus `VARIABLES_GRACE_MS`; a bracket write, Object.assign or
  `.name =` in code that touches the variables API counts as an edit) and the
  report gets `variables` (count, names), and `repainted` (layers whose only changes are paint),
  `ownChanged`, `ownProps` — `changed` and `props` stay as they were. The layers of an instance have ids
  `I<instance>;<layer>`: those of an instance the script made are part of making it, and are dropped with
  it when it is removed (`underCreated`, `purgeUnder`); Figma reports `width` and `height` (not `x`/`y`) for
  an auto-layout frame that grows or shrinks (checked live).
- **A paint bound to a colour variable has the colour's alpha as its opacity.** `setBoundVariableForPaint`
  and the layer give it that, and Figma's UI has no other. A bound paint written again with an opacity of its
  own is drawn so, and `clone()` keeps it, but an instance of a component holding it reads the variable's alpha
  at once, written once or twice (checked live), and so does the layer when the variable's value changes
  (checked live, #11) or at a copy and paste (seen by a designer). The tint turns solid long after the script,
  so `finishRun` looks at the paints of the layers a script that may write made or repainted (`ownOpacity`, the
  layers of a new instance that it painted too) and puts what it finds in the reply's `notice`. Not for `-R`, a
  quick read, or a script that was aborted or ran out of time; it looks at 500 layers for 500 ms at most and
  never past the deadline. It comes after the run is closed (`RUNS`, `HISTORY`): it waits for Figma, and a
  designer's edit in that wait must not count as the script's. A composed colour variable (`{ color, opacity }`,
  the opacity in percent) reads that opacity on the paint and in `resolveForConsumer(node).value.a`, and keeps
  it through `clone()`, instances and changes of its base colour; another opacity written over it is read back
  (checked live) and warned of. A value that comes back as no colour is passed over (`colourAlpha`). Paint
  styles need no look: writing `fills` over a style's paint detaches the style, and where it bound a variable
  the paint reads 100% with the binding kept (checked live).
- **`documentchange` does report annotations**, as a `PROPERTY_CHANGE` with `annotations` in `properties`,
  though the Plugin API typings don't list that property: `-R` and `undo` work for them (checked live). Groups,
  sections and boolean layers have no `annotations`, and a script's write there does nothing, silently.
- **Deleting a component or a component set isn't reported** in `documentchange`: it is missing from the
  report, `-R` can't roll it back, and `undo` refuses after a script that only deleted components
  (`.remove()` is in `VARIABLE_WRITES`).
- **Every `addComponentProperty` is a separate Cmd+Z step.** `undo` and `-R` go back step by step while
  traces of the script remain — created layers present, deleted ones absent (`revertSteps`) — and never past
  a step that doesn't touch its layers. Properties of an existing component can't be checked this way; the
  answer warns.
- **A change of the selection and a switch of the page are Cmd+Z steps of their own**, the designer's clicks
  among them, and `documentchange` reports neither. Checked live: after a script, clicks in the Layers panel
  made `triggerUndo` take back a click, not the script, and so did a page switch, whose undo switches the
  designer's page back; a selection a script sets becomes a step at the script's `commitUndo`, and one left
  uncommitted (`-R`) goes with the step before it. A version saved meanwhile, a `-R` read, a `shot`, a moved
  view and a layer on another page leave the stack as it was. So `undo` and `-R` count those events since the
  script (`PICKS`, `onPick`) and take back at most as many steps that changed only the selection or the page
  (`pickKey`) before the script's. What revertSteps's own undo puts back fires the events too, so they are not
  counted while it runs (`PICKS.paused`), and an undo that keeps the script in HISTORY moves its `picksAtEnd` past
  the steps it took back. Figma may fire one event for several steps (a script that calls `commitUndo` between
  selections): one such step past the count, or past `SELECTION_STEPS_MAX`, stops the undo with `more`, which
  keeps the script and lets the next `undo` take back up to `SELECTION_STEPS_MAX`; with no event since the
  script, such a step is older than it, and the undo answers `NOOP_UNDO`. Left as it is: when Figma's history has
  lost the script's step and the clicks were counted right, an older selection step reads as `more` too, and the
  next undo may take back up to `SELECTION_STEPS_MAX` older selection steps before it meets another's step
  (`foreign`). A step that changes nothing at all means Figma's history no longer has the
  script's step: the trace keeps what the script left in the properties it changed (`valuesOf`, up to
  `VALUES_LAYERS` layers; a long value as its length and a hash), and an undo after which none of them is
  different (`valuesMoved`), no layer it made is gone and none it removed is back answers `NOOP_UNDO` and keeps
  the script in HISTORY. In 1.15.0 such an undo said `undone`.
- **`undo` walks back through the scripts of this plugin run**, whoever ran them under the same `-A`. A second
  `undo` may undo someone else's cleanup — read "can still undo".
- **Checkpoints go to the file's version history**, visible to everyone with access. The time of the last one
  per file is kept in `~/.cache/figaro/checkpoints.json`; the tests use a temporary folder
  (`tests/conftest.py`).
- **The CLI starts the bridge** when nothing listens on 8788 (`cli_extras.autostart`) and waits up to 6 s for
  the plugin; another program on the port gets no token and no bridge on top of it. A background Figma window can take a minute to connect — then the first call says "run it
  again". `FIGARO_AUTOSTART=0` keeps the bridge stopped. The bridge exits after 3 idle hours.
- **`shot` captures what Figma shows:** a layer that sticks out of a frame with `clipsContent` comes out cut.
  An export also takes in what sticks out of the layer (a shadow, an outside stroke, the children of a frame
  that doesn't clip: a 200×100 card with a shadow gives 248×148), and a text layer comes out cut to its
  letters; `useAbsoluteBounds` (`--absolute`) gives the layer's own box in PNG, JPG, SVG and PDF alike.
  Cutting tall pictures into parts needs Pillow; without it there is one file and a warning. Figma's export
  never includes the page's background: everything unfilled is transparent. `shot --bg page|#hex` (and
  `exec --shot-bg`) paints one under a PNG or JPG in the CLI with Pillow (`cli_extras.paint_bg`; without Pillow it
  is refused, not skipped; `exec --shot-bg` is checked before the script is sent, and without `--shot` it is
  refused). `page` reads the page's first visible `backgrounds` paint in the same script as the export
  (`shot_code`, no plugin change, so it works with any plugin): a SOLID one gives the colour, anything else
  null, which after an `exec` script is a `⚠ --shot` line and exit 1, not a refusal. A see-through page colour
  is laid over white. Figma's JPG has no alpha, so for a JPG `--bg` asks for a PNG and encodes the JPG once. The default stays a transparent PNG: other programs call `shot --raw` for assets.
- **Figma's official skills call `figma.createAutoLayout()`, `node.query()` and `node.set()`** — APIs of their
  MCP server only, not the public Plugin API. Check against the Plugin API typings before porting a recipe.
