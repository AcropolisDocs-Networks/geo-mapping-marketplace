# Hooks (on since 1.17.0; the timing hook since 1.17.2; PowerShell and Windows since 1.17.3; Cowork's device shell since 1.20.1; the hand-off check since 5.20.0, for every kind since 5.24.0)

The plugin is built for Claude Cowork; hooks run there as in Claude Code (not in plain chat). In a Cowork session the map scripts run through
`Bash` (the session's workspace) or, on a linked computer, the device shell (`mcp__...__device_bash`); the shell hooks match both. A map trace (2026-11-17, a Cowork session) shows the timing hook measuring 35 of its 39 map calls and the pre-export check stopping
14 builds, so they fire in Cowork. On a linked computer the pre-export check judges a MapSpec only where it can read the file; one
it cannot reach passes, and the build's own spec lint reports the same findings.

**One process before a tool call (1.22.0).** Until 1.21.2 `PreToolUse` carried two entries, so every shell call in every session started two Python processes before it ran, the timer and the pre-export check, in sessions that never made a map as well. `hooks/dispatch.py` is now the one `PreToolUse` entry: it reads the event once, lets `map_timing.py` record the start of one of this plugin's own calls, then asks `pre_export_lint.py` for its verdict. The exit code is the check's alone. A call that hands a file over (`SendUserFile`, `device_commit_files`, an `Artifact` publish) goes to `handoff_check.py` instead, in the same process. After a call the timer still runs by itself, and the reminder runs on a submitted prompt: four processes' worth of entries instead of five, one before each call instead of two.

`hooks.json` turns on the hooks below. The pre-export check and the reminder were written in v0.14 and kept off until the hooks spike (Appendix H, P7) had
been run; on 2026-11-15, in a Claude Code 2.1.325 session with the built plugin, the pre-export hook stopped this plugin's build of a
MapSpec with blocking findings, let an unrelated command through untouched, and the reminder hook's note reached the model. The timing hook
came in 1.17.2, so that `map-trace` reports measured times instead of bounds. 1.17.3 made them see PowerShell calls: the 1.17.2 PC test
(Windows 11, Claude Code with Git Bash) found the map builds running through Claude Code's PowerShell tool, which the Bash matchers missed.

| Hook | Triggered by | What it says | What it never does |
|---|---|---|---|
| `handoff_check.py` (5.20.0; 5.24.0 for every kind) | `PreToolUse` (through `dispatch.py`) on `SendUserFile`, `mcp__...__device_commit_files` and `Artifact` (a publish: `file_path`, `file_paths`, the sources in `files`) | For each file handed over that is this plugin's (it has a record, a provenance sidecar, the plugin's file name, a hash that a record in the work folders holds, or the plugin's mark inside it), one line per thing that must be said, from the build's record (`deliver.record_path`): no record (MAP-RUN-006: made off the road, or a copy whose record did not travel); built with BLOCK findings (which); stale (the file's hash is not its record's, the record is a draft's, or the grade is of an earlier picture); not graded (why), or no verdict on a kind the registry grades (`gmap.py grade`, `--of KIND` for a made kind); below the floor, with the statement to say word for word, or repairs pending; a licence term not met (the terms register, MAP-LIC-019). A graded deliverable above the floor says nothing. The lines go to the model as context. | Refuse or delay a call (it always exits 0); unpack a zip (it reads the listing only); read a file beyond its record, its hash and, for a file with no record, the plugin's mark; look at another plugin's files or at a file type no kind of the registry has. |
| `pre_export_lint.py` | `PreToolUse` (through `dispatch.py`) on the shell tools, when the command runs this plugin's own `build_map.py`, `webmap.py` or `map_restyle.py --build` with a `--spec` | Before the build, the spec lint on that MapSpec; a SheetSpec (a top-level `sheet_version`, built by `build_map.py --spec`) is checked as a SheetSpec, against its own schema and for its panels' MapSpecs (MAP-PNL-001); a restyle is linted as the restyle will leave the MapSpec (map_restyle's own parser and `apply`, nothing written), so a restyle that fixes a BLOCK runs. A BLOCK stops the command (exit 2) with the findings on stderr, and the stop goes to the hook log. | Act on any other command (it exits 0 at once, untouched); stop a command it cannot judge (an unreadable spec, a missing module, an old jsonschema: the build lints again and is the gate that counts). |
| `credentials_reminder.py` | `UserPromptSubmit` | Looks for a key, token or password in the person's message with the credentials scanner (`credentials.pasted_finding`, MAP-CRED-007: the `redact` patterns, known key shapes, a Census key in context) and a few bare key shapes. When one is there, adds a reminder to the model: do not repeat, store or use it; keys go in the person's own credential folder (`map-credentials add NAME`), and a key typed into the chat should be revoked and rotated. It also gives the rules digest (`map_rules.py`, below). | Print the secret; block the message; write the message to the hook log (it gets the time and how many kinds of secret). |
| `map_rules.py` (4.2.0; 5.24.0 for every kind) | `UserPromptSubmit`, through `credentials_reminder.py`, when the message asks for a map or any other deliverable | The standing rules (`data/policy.yaml` `digest`), once a session; for an atlas, a video, slides, an export, a sheet, a story page or carousel or a restyle, one line more per kind asked for (at most three) with the road's command for it. | Act twice in a session; block the message; write the message anywhere (the hook log gets `{"e": "digest"}`). |
| `map_timing.py` | `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, matcher `Bash\|PowerShell\|mcp__.*device_bash\|mcp__.*geo-spatial-mapping.*` | Records the start, end or failure of a call only when it runs one of this plugin's scripts or lints with Python, or is a tool of this plugin's map server: the call's id, the time, the runtime's own duration, the exit code at the head of a failure, and the script or tool name. | Print anything; exit other than 0; record the command, an argument, a result or an error text. |

`dispatch.py` and `hook_log.py` are the shared parts: one process before a call, and the log below. `hook_registry.py` (5.24.0) reads the
deliverables registry (`data/deliverables.yaml`) through `scripts/deliver.py` for the hand-off check and the digest: the file types that
are a deliverable, whether a kind is graded, each kind's words and the road's command for it. The registry as `deliver` resolves it is kept
as JSON in the work folder (`cache/deliverables-<key>.json`, only when that folder exists already: a hook never makes the plugin's
folder in a project it was not used in), named by the registry's and `deliver.py`'s size and time, so a hook reads PyYAML and the YAML
file only when one of them changed.

**What the pre-export check watches, and what it does not.** It watches `build_map.py`, `webmap.py` and `map_restyle.py --build` run with
`--spec`, the commands a session runs by hand. It does not watch the road (`gmap.py draft`, `build`, `make`) or the other builders
(`atlas.py`, `story.py`, `map_export.py`, the video tools, `pptx_adapter.py`, `pipelines.py`): each lints the MapSpec in its own process
before it draws (the road's build runs `build_map.py` in a process of its own, whose plan lints the spec and stops on a BLOCK), and the road
names no MapSpec on its command line (it is the job's), so a hook in front of them would lint the same file twice and add its time to
every call.

**The hand-off check, in more detail (5.24.0).** A file is found in the call by its own path (a relative one from the event's `cwd`; an
Artifact's `files` from its `root`; `device_commit_files` by the staged copy). Its record is the one `deliver.record_path` finds (the same
stem beside it, in `out/` or the folder above, a record whose `files` lists it, or the stem without a variant's tag before the date, as
`_social_v20261209.png`). A copy with no record beside it is matched by its hash to a record in the plugin's work folders (each job's build
and output folders), so a renamed copy is said as its original. A zip is read by its listing: each member of this plugin's is said with
what its record beside the zip or in the work folders says; a member whose record travels inside the zip is left to that record. Whether a
kind is graded is the registry's `grade` stage (a data export is not; a video, a deck, a page, an atlas and a map are).

**The hook log.** One file per session, `<working folder>/traces/hooks/<session id>.ndjson` (the plugin's `.geo-mapping/` for the folder
the session runs in; `GEO_MAPPING_HOME` overrides), written by `hook_log.py`. It is this plugin's alone: not beside the transcript, and
never another plugin's log, so it cannot collide with the acropolisdocs run-trace. `map-trace` joins it to the transcript by the call's id.

None of the hooks reaches the network. If a hook cannot read what it needs it lets the work go on: the build's own lint is the gate.

**The command form (1.17.3).** Each command is

```
GMAP_HOOK_PY="${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe"; [ -f "$GMAP_HOOK_PY" ] || GMAP_HOOK_PY=python3; "$GMAP_HOOK_PY" -c "<a short program>" "${CLAUDE_PLUGIN_ROOT}/hooks/<script>.py"
```

The first part picks the interpreter: on Windows the plugin's private environment (the one `mcp/setup.cmd` builds), because `python3`
there is usually the Microsoft Store stub; anywhere else, or before that environment exists, `python3`. The program drops the working
folder from the import path (so a `json.py` in the person's project never runs inside a hook), checks that the script is there, and runs
it. The plain form `python3 "<root>/hooks/x.py"`, which 1.17.0 shipped, exits 2 when the file is missing, and a `PreToolUse` hook that
exits 2 refuses the call: a plugin updated while a chat was open (the chat keeps the old plugin folder, which the update removed), or a
`${CLAUDE_PLUGIN_ROOT}` the host did not expand, refused every Bash call in that chat. Now a missing script exits 0, silent; only the
pre-export check's own verdict exits 2. The edition lint (MAP-ED-005) refuses any other form, and `tests/test_hooks_1172.py` and
`tests/test_hooks_1173.py` run every shipped command through a shell against a missing root, an unexpanded variable, a planted module,
and with and without the private environment.

**Nothing rewrites `hooks.json` (1.17.3).** 1.17.0 to 1.17.2 had `mcp/launch.cmd` run `hooks/pin_python.py` at every server start to write
the interpreter's path into this file. A plugin installed from a marketplace added by local path runs in place, from the folder it was
added from, so that edit landed in the person's own repository. The interpreter is now chosen in the command, and `pin_python.py` is gone.

**PowerShell (1.17.3).** On Windows with Git Bash installed, Claude Code's PowerShell tool is on by default for claude.ai accounts and is
the primary shell, so a build can arrive as `& "C:\...\python.exe" "C:\...\scripts\build_map.py" --spec map.yaml`. The pre-export check
and the timing hook read both shells through `scripts/shell_calls.py` (which `map-trace` shares): Windows path separators, the `&` call
operator, an interpreter held in a variable, `python.exe` and the `py` launcher, and `Set-Location` or `Push-Location` before the build. A
literal folder before `scripts/build_map.py` counts only when it is a copy of this plugin (it holds `scripts/gmap_common.py`). A script
path kept in a variable (`"$root\scripts\build_map.py"`) is timed but cannot be linted, since the folder is not in the command: the
build's own lint stops it.

**Windows.** Hook commands run in Git Bash (the documented hook shell there). Without the private environment (a machine where the server
runs on a system Python that already has its packages), the hooks use `python3`; if that is the Store stub, each hook shows a notice and
never a refusal, since its exit code is not 2. A Windows machine without Git Bash, where the host falls back to PowerShell for hooks, has
not been tested.

## Turn one off

Delete its block from `hooks/hooks.json` in the installed plugin and start a new session; `optional/hooks.json` holds the shipped set to
copy back. Turning off the timing hook means its three blocks (the `map_timing.py` ones); `map-trace` then reports bounds again. The
hand-off check rides on the `dispatch.py` block: to turn it off alone, take `|SendUserFile|mcp__.*device_commit_files|Artifact` out of that
block's matcher. The rules digest rides on the reminder: to turn it off alone, empty `digest:` in `data/policy.yaml`. To ship a
build without them, empty `src/hooks/hooks.json` before `tools/build_edition.py`; the edition lint (MAP-ED-005) accepts either: every tool
event names a tool in its matcher, the prompt hook, which takes none, runs a script under `${CLAUDE_PLUGIN_ROOT}/hooks/`, and every command
is the guarded form.

## Test them

By hand, from the plugin's folder (no session needed):

```bash
# passes: not this plugin's script
echo '{"tool_name":"Bash","tool_input":{"command":"ls -la"}}' | python3 hooks/pre_export_lint.py; echo "exit $?"
# stops with exit 2: a MapSpec with no message (MAP-SPEC-002); give a path to a real spec of yours to see it pass
printf 'mapspec_version: 1\nid: t1\nlayers: []\n' > /tmp/bad.yaml
echo '{"tool_name":"Bash","cwd":"/tmp","tool_input":{"command":"python3 \"$GMAP_ROOT/scripts/build_map.py\" --spec bad.yaml --out out"}}' | python3 hooks/pre_export_lint.py; echo "exit $?"
# a reminder in JSON; the key itself is not printed
echo '{"prompt":"my key is AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAK please map"}' | python3 hooks/credentials_reminder.py
# the timing hook: nothing printed, one line in /tmp/gm/traces/hooks/s1.ndjson
echo '{"hook_event_name":"PreToolUse","session_id":"s1","tool_use_id":"t1","tool_name":"Bash","tool_input":{"command":"python3 \"$GMAP_ROOT/scripts/build_map.py\" --spec x.yaml"}}' | GEO_MAPPING_HOME=/tmp/gm python3 hooks/map_timing.py; cat /tmp/gm/traces/hooks/s1.ndjson
# the hand-off check: a line for a map with no record or no grade; give the path of a map you built and graded to see it say nothing
echo '{"tool_name":"SendUserFile","cwd":"/tmp","tool_input":{"files":["out/acropolisdocs_x_letter-landscape_v20261209.png"]}}' | python3 hooks/dispatch.py
```

In a session, with the hooks on: ask for a map from a MapSpec with no `message`, and the build should be stopped before it starts with
the MAP-SPEC-002 line; paste a made-up key such as `GEO_MAPPING_KEY_CARTO_POSITRON=abc123456` in a message, and the answer should not
repeat it and should say where keys go. Then run one unrelated Bash command and one request to another plugin and check that no hook said
anything. Build one map, then run `map-trace`: its `Hooks` line should show the build measured, the stop and the reminder. To check the
update case, keep a chat open, install the plugin again, and run one Bash command in that chat: it must run, not be refused.

`tests/test_self_description.py`, `tests/test_hooks_1172.py` and `tests/test_release_5240_hooks.py` (the hand-off check on every kind, a SheetSpec,
a restyle, the digest per kind) run the same cases in the test suite.

## The map rules digest (4.2.0; 5.24.0 for every kind)

`hooks/map_rules.py` is called by the `UserPromptSubmit` entry (`credentials_reminder.py`), so `hooks.json` did not change. When the
person's message asks for a map (a making verb near "map", a map kind by name, a challenge name or one of this plugin's commands, with
`map-export` and `map-run`) or for another deliverable in its own words (an atlas, a time-lapse, a camera tour, a flythrough, an events
video, slides, an export, a comparison sheet, a story page, a carousel, a restyle: `ASKS` in the script, one entry per kind of the
registry) it adds the lines of `data/policy.yaml`'s `digest` to the model's context, once a session: the defaults to keep, that a changed
default needs the person's words in `asks:`, where data comes from, and to read the build's digest. For a kind other than the print map
it adds one line per kind asked for (at most three): the kind's words and the road's command, from the registry (`gmap.py build --as
atlas`, `gmap.py make video.tour` then `gmap.py grade --of video.tour`, `gmap.py make slides`, `gmap.py make export.picture`, `gmap.py make
story.page`, ...), and for a restyle `gmap.py set KEY=VALUE --asked "..."` then build and grade. It writes one line to the hook log
(`{"e": "digest"}`, never the message) so it is given once. To check it by hand:

```bash
echo '{"session_id":"s9","prompt":"make a map of Tempe cell sites","cwd":"/tmp"}' | GEO_MAPPING_HOME=/tmp/gm python3 hooks/credentials_reminder.py
echo '{"session_id":"s10","prompt":"make a camera tour of the sites","cwd":"/tmp"}' | GEO_MAPPING_HOME=/tmp/gm python3 hooks/credentials_reminder.py
```
