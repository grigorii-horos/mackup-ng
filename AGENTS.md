# AGENTS.md

## Purpose

This fork of `mackup` adds path templating in application config definitions
(`src/mackup_ng/applications/*.toml`). App definitions are **flat TOML** (not the
upstream INI `.cfg`, and no `[application]` wrapper): top-level `name` and a
`files` array, plus an optional `[mapped_files]` table and action
blocks (see "Units of work"):

```toml
name = "Code"
files = [
    "${MACKUP_XDG_CONFIG}/Code/User/{snippets,keybindings.json,settings.json}",
    "[mac:Library/Application Support/Code,~/.config/Code]/User/tasks.json",
]

[mapped_files]
".config/app/grisa.profile/user.js" = ".config/app/profile/user.js"
```

A legacy `[application]` table (with `name`/`files`/`source_env`
inside) is still accepted as a fallback, but new configs use the flat form.

When editing or adding app configs, use the fork features below to avoid
duplicated platform-specific entries.

## Fork Path Templating (toml files)

Path templating is supported in `files` array entries (and both
sides of `[mapped_files]`). Selectors/braces/vars are just text inside the TOML
strings, so no escaping quirks apply.

### Built-in XDG variables (dual-path, `${MACKUP_XDG_*}`)

These are reserved Mackup-owned variables (NOT env vars) that mimic the XDG base
directories on **every** OS — even systems that don't set the `XDG_*` env vars.
The `MACKUP_` prefix keeps them from clashing with a real `${VAR}` env
reference; `XDG` marks the semantics. Each resolves to a platform-specific
**local** path and a canonical Linux **backup** path:

- `${MACKUP_XDG_CONFIG}` -> `.config` (Linux) / `Library/Application Support` (macOS) / `AppData/Roaming` (Windows)
- `${MACKUP_XDG_DATA}` -> `.local/share` (Linux) / `Library/Application Support` (macOS) / `AppData/Local` (Windows)
- `${MACKUP_XDG_STATE}` -> `.local/state` (Linux) / `Library/Application Support` (macOS) / `AppData/Local` (Windows)
- `${MACKUP_XDG_CACHE}` -> `.cache` (Linux) / `Library/Caches` (macOS) / `AppData/Local` (Windows)

### Environment variables (`${VAR}` + `source_env`)

Any `${VAR}` whose name is **not** a reserved `MACKUP_*` built-in is resolved as
a real environment variable, falling back to `KEY=VALUE` lines in the files
listed in the app's `source_env`. Unlike the built-ins, an env var expands to
the **same** value on both the local and backup side, so use it only for
relative, machine-specific fragments (a profile dir name, a hostname). An
unresolved var, or one that yields an absolute path, skips just that entry.

```toml
name = "Firefox"
source_env = ["~/.config/mackup-env"]   # KEY=VALUE lines; env takes priority
files = [
    "${MACKUP_XDG_CONFIG}/firefox/${FF_PROFILE}/prefs.js",
]
```

Resolved by `appsdb._expand_env_vars` / `_lookup_source_env`.

### Platform selector

Use `[...]` to choose a path fragment by platform:

- Syntax: `[linux:...,mac:...,windows:...,fallback]`
- The last unkeyed item is the fallback.
- The fallback is also the canonical backup path used in the Mackup storage.

Selector semantics in this fork:

- local path = platform-specific value (or fallback if no matching key)
- backup path = fallback (or selected path if no fallback is provided)
- built-in variables in backup paths are resolved to Linux canonical values
  (`${MACKUP_XDG_CONFIG} -> .config`, `${MACKUP_XDG_DATA} -> .local/share`, etc.)

Examples:

- `${MACKUP_XDG_CONFIG}/[mac:Blender,blender]`
- `${MACKUP_XDG_CONFIG}/[mac:Sublime Text 3,sublime-text-3]/Packages/User`
- `[mac:${MACKUP_XDG_CONFIG}/MyApp/config.json,linux:${MACKUP_XDG_CONFIG}/myapp/config.json,${MACKUP_XDG_CONFIG}/shared/myapp-config.json]`

### Brace expansion

Use `{...}` to define multiple entries in one line:

- `${MACKUP_XDG_CONFIG}/Code/User/{snippets,keybindings.json,settings.json}`

Brace groups are expanded recursively (cartesian product when multiple groups
are present).

### Explicit local → backup mapping (`[mapped_files]`)

`files` keeps local path == storage layout. To decouple them,
use a `[mapped_files]` table of `LOCAL = BACKUP` pairs (TOML quoted keys/values):

```toml
[mapped_files]
".config/app/grisa.profile/user.js" = ".config/app/profile/user.js"
```

- Key is the local file; value is where it lives in the backup folder.
- Paths are quoted TOML strings, so spaces, dashes, colons, even `->` are safe.
- Both sides still honor selectors, built-in vars and braces (brace groups are
  zipped pairwise, so `.local/{a,b} = .backup/{a,b}` maps a→a, b→b).
- Lets machine-specific local paths (e.g. a per-machine Firefox profile dir)
  share one canonical backup path. Parsed from the `[mapped_files]` table in
  `appsdb.__init__` + `_pair_to_exprs`.

The model is destination-keyed: the local path is the unique key, the backup
path is the source. Two consequences:

- **Fanout** — several keys may share one backup value, so one backup file
  feeds several local files. All members of the group are peers: the newest
  mtime wins and is copied to every other member; directories merge entry by
  entry, so all members converge to the union of their contents.
- **Override** — when a later config claims a destination already claimed by
  an earlier one, the earlier pair is dropped. Read order decides: stock
  configs (alphabetical), then `$XDG_CONFIG_HOME/mackup/applications`; within
  a file, `files` then `[mapped_files]` in declaration order. A backup file
  left with no destination is untouched and reported by `mackup sync -v`.
- **Deletions** propagate on their own (`deletions.py`; there is no
  `mackup rm`). Before the file sync, every file of every group this run
  syncs is compared with the machine-local snapshot of the last sync
  (`$XDG_STATE_HOME/mackup/sync-snapshot.json`) and the per-host tombstones
  in the backup folder (`.mackup-tombstones/<host>.json`, keyed by backup
  path). Deleted here (in the snapshot, gone locally, no copy changed) →
  deleted from the backup source and every sibling destination, and
  tombstoned. Tombstoned and absent from the backup → the stale local copies
  are deleted. An edit always beats a deletion; absence from the backup
  without a tombstone never deletes. Victims are moved to
  `.mackup-trash/<date>-<host>/`, more than `CONFIRM_THRESHOLD` (20) of them
  needs confirmation, and a destination whose parent directory is missing is
  unavailable, not deleted (and keeps its snapshot entries). With no
  snapshot entry, a local copy is stale only if neither its mtime nor its
  ctime is newer than the tombstone. The legacy `.mackup-deletions` log is
  read as tombstones dated by the log's mtime and never written or deleted
  (`legacy_tombstones`), so older mackup-ng versions keep working. Design:
  `docs/superpowers/specs/2026-11-24-deletion-tracking-design.md`.
- **Conflicts** (`conflicts.py`): when the newest copy is about to replace
  one that *also* changed since the snapshot (and differs), the loser is
  first copied to `.mackup-conflicts/<date>-<host>/{home,backup}/<path>` in
  the backup folder (`ApplicationProfile.guard_conflict`, per file and per
  directory entry). Newest still wins; no snapshot entry → no conflict. If
  the copy cannot be saved, the loser is left alone.
- **Same content** (`ApplicationProfile.same_content`): two regular files
  with identical bytes are never copied over each other; the older mtime is
  moved up to the winner's (not on a dry run). Checked before conflicts.
- **Risky deletions** (`deletions.risks`): besides more than
  `CONFIRM_THRESHOLD` victims, a sync asks first when a deletion hits
  mackup's own config dir, or when one other host decided
  `REMOTE_CONFIRM_THRESHOLD` (5) or more of them.
- **Hosts** (`hosts.py`): every real sync writes
  `.mackup-hosts/<host>.json` (`version`, `os`, `last_sync`) in the backup
  folder and warns about hosts active within `STALE_AFTER` (90 days) that run
  an older release. `mackup hosts` lists them, plus hosts known only from
  their tombstone file (version unknown).

## Processing Order

Paths are resolved in this order:

1. Platform selector `[...]`
   Produces local path and canonical backup path
2. Built-in variables (`${MACKUP_XDG_CONFIG}`, `${MACKUP_XDG_DATA}`, `${MACKUP_XDG_STATE}`, `${MACKUP_XDG_CACHE}`)
   Local path uses current OS mapping; backup path uses Linux canonical mapping
3. Environment variables (any other `${VAR}`, from env / `source_env`)
   Same value on both sides; unresolved or absolute → entry skipped
4. Brace expansion `{...}`

## Config Style (This Fork)

- Prefer `files` only.
- Upstream `xdg_configuration_files` is unsupported. Use `${MACKUP_XDG_CONFIG}/...` in `files`.
- Prefer a single templated line over duplicated macOS/Linux entries when
  semantics are the same.
- If macOS path naming differs, prefer a selector inside `${MACKUP_XDG_CONFIG}`, e.g.
  `${MACKUP_XDG_CONFIG}/[mac:Foo App,foo-app]`.
- Keep `Library/Preferences/...` entries as-is unless there is a clear
  cross-platform equivalent.

## Safety Notes

- Paths that start with selectors (e.g. `[mac:...,fallback]/...`) are supported
  by this fork, but they rely on fork-specific parsing logic in
  `src/mackup_ng/appsdb.py`.
- Upstream Mackup may not support these templates.

## XDG layout, markers and action blocks

Config, custom app definitions, ignore definitions and marker DEFINITIONS
live under `$XDG_CONFIG_HOME/mackup/` and are synced (mackup's own app
profile, `src/mackup_ng/applications/mackup.toml`, lists `.config/mackup`).
dconf dumps live under `$XDG_DATA_HOME/mackup/` and are synced too
(`.local/share/mackup`). Only marker STATE is machine-local, and is
deliberately left out of that sync list:

```text
$XDG_CONFIG_HOME/mackup/     (~/.config/mackup)       synced
    config.toml               main config, TOML
    applications/*.toml       application profiles
    ignores/*.toml            ignore definitions
    markers/*.toml            marker DEFINITIONS
$XDG_DATA_HOME/mackup/       (~/.local/share/mackup)  synced
    dconf-backup/*.dconf      dconf dumps
$XDG_STATE_HOME/mackup/      (~/.local/state/mackup)  NOT synced
    markers/                  marker STATE flags, machine-local
    sync-log.json             what the last sync did, for `mackup info`
    sync-snapshot.json        what the last sync saw, for deletion tracking
```

There is no separate `sets/` or `backup.d/` directory: everything imperative is
an action block inside an `applications/*.toml` config (a file may be sync-only,
block-only, or both). A pre-sync executable is just a `[run]` block with
`phase = "pre"`. See "Units of work" below.

Marker **state** (which markers are on) is the only machine-local part of this
layout; it lives in `$XDG_STATE_HOME/mackup/markers/` (default
`~/.local/state/mackup/markers/`). There is no legacy-layout migration: the
pre-XDG config file and home directory (named by `constants.LEGACY_CONFIG_FILE`
/ `LEGACY_HOME_DIR`) are rejected outright, with a message pointing at the new
paths (`Config._reject_legacy_layout`); markers left behind in that pre-XDG
home directory are never picked up (`test_no_legacy_marker_migration`).

Code: `src/mackup_ng/{appsdb,blocks,conditions,hooks,dconf,dirs}.py`. `dirs.py`
is the single resolver for every `XDG_*` environment variable mackup-ng reads
— nothing else in `src/mackup_ng/` may read one directly (`grep -rn "XDG_"
src/mackup_ng/` should only turn up comments/docstrings and `dirs.py`
itself). It resolves the four XDG bases and every path under them
(`config_dir`, `data_dir`, `state_dir`, `cache_dir`, `config_file`,
`custom_apps_dir`, `custom_ignores_dir`, `custom_markers_dir`,
`markers_state_dir`, `dconf_backup_dir`), plus `user_config_home()` — the raw
`$XDG_CONFIG_HOME`, unqualified by `mackup/`, for the one path mackup-ng
writes into another application's own config tree (the systemd user drop-in
directory in `blocks.py`). `constants.py` holds the dir/file names
(`APPS_DIR`, `IGNORES_DIRNAME`, `MARKERS_DIRNAME`, `MARKERS_DEFS_DIRNAME`,
`DCONF_DIRNAME`, `CONFIG_FILENAME`) plus the two pre-XDG names kept only to
reject them (`LEGACY_CONFIG_FILE`, `LEGACY_HOME_DIR` — see `constants.py`).

### `mackup sync` order

1. dconf dump (backup-role machine).
2. deletions: plan against snapshot + tombstones, confirm if large, move
   victims to the trash (`deletions.py`).
3. per config (sorted by id): walk its units in `slot` order — `pre` blocks,
   the top-level unit, `during` blocks (the default phase), `post` blocks —
   syncing each unit's files, then running its action; one summary line per
   config.
4. snapshot refresh (not on `--dry-run`), then dconf load (restore-role
   machines).

`mackup sync <app>...` narrows all of this to the named configs (intersected
with `config.toml`'s selection) and skips both dconf steps. Steps 1–2 are
`syncplan.plan_sync`, which `mackup status` (`status.py`) shares: it runs the
plan against a dry-run `ApplicationProfile` and prints one symbol per changed
group (`↑ ↓ ⇄ ! ✗`).

### User-facing helpers

- `mackup add|forget [--app=<id>] <path>...` (`custom.py`) edits
  `~/.config/mackup/applications/<id>.toml` (default `local`) as **text**, so
  comments survive, and re-parses the result: an edit that changes anything
  but the one `files` entry is refused. Paths containing `{ } [ ] ${` are
  refused (they would be read as templates).
- `mackup check` (`check.py`) runs before `Mackup()` is built, so a broken
  `config.toml` is reported, not fatal. App-config problems come from
  `ApplicationsDatabase.warnings` (`_warn` both prints and collects; build it
  with `quiet=True` to only collect) — route any new config warning in
  `appsdb.py` through `self._warn`, or `check` will not see it.
- `mackup diff [--saved] <path>...` (`diff.py`) resolves the path with
  `info.find_match` and diffs backup → home; `--saved` diffs the newest
  trash/conflict version (`recovery.find`) → current copy.
- `mackup schedule enable|disable|status` (`schedule.py`) writes a systemd
  user service+timer (`mackup-sync.*`) or a launchd plist, running
  `mackup-ng sync --notify`. `--notify` (`notify.py`: notify-send /
  osascript / termux-notification, failures silent) fires on conflicts,
  errors, and any non-zero exit — `main()` wraps `dispatch()` for that.
- docopt quirk: a help line that *starts* with `--flag` (even in "Modes of
  action") is parsed as a second option definition and breaks parsing. Keep
  `--flags` off the start of lines outside the Options section.
- `mackup trash --purge [--older-than=<days>]` deletes runs whose name-stamp
  is older than N days (default 90), after confirming.
- `mackup trash` / `mackup restore <path>...` (`recovery.py`) list and undo
  runs in `.mackup-trash/` and `.mackup-conflicts/`. A restored file gets a
  fresh mtime (it must win the next sync); whatever it replaces is moved to
  the trash.

`mackup apply` walks every config's units the same way but only runs their
actions — it never syncs files.

`[run]` blocks receive a `MACKUP_*` environment contract (`hooks.hook_env`):
`MACKUP_PHASE`, `MACKUP_ROLE` (backup if the `backup` marker exists, else
restore), `MACKUP_OS`, `MACKUP_ARCH`, `MACKUP_HAS_GUI`,
`MACKUP_CONFIG_DIR` (=`~/.config/mackup`), `MACKUP_DATA_DIR`
(=`~/.local/share/mackup`), `MACKUP_STATE_DIR` (=`~/.local/state/mackup`),
`MACKUP_BACKUP_DIR` (=`Config.fullpath`, the storage folder Mackup syncs into —
resolves the configured engine/path, so configs never hard-code
`~/Sync/Configs/Mackup`), `MACKUP_MARKERS_DIR` (=`~/.local/state/mackup/markers`),
`MACKUP_DCONF_BACKUP_DIR` (=`~/.local/share/mackup/dconf-backup`).

### Markers CLI

- `mackup mark <name>` — set a marker (write a flag into the XDG state dir).
- `mackup unmark <name>` — remove a marker.
- `mackup markers` — list known + active markers.

Names are validated (`A-Z a-z 0-9 . _ -`, no `.`/`..`). Any name can be set
(custom markers are allowed); the *known* set is just what has a definition.

**Definitions** are one `<name>.toml` per marker in the **same TOML format as app
definitions** (`tomllib`): a `[marker]` table with `name` (human label, mirrors
the app `name` key) and optional `order`. Discovered like app defs — built-ins
ship in the package (`src/mackup_ng/markers/*.toml`: backup, low-resource,
no-linger, no-apikey, no-dconf), local ones live in
`$XDG_CONFIG_HOME/mackup/markers/*.toml` and override a built-in of the same
name. Loaded by `hooks.load_marker_defs()`; `markers_report()` lists them
sorted by `order` then name.

### Units of work (`blocks.py`, `conditions.py`, `appsdb.Unit`)

A config is not a file list with hooks bracketing it — it is an **ordered
sequence of units of work**. `appsdb.ApplicationsDatabase` parses each config
into a list of `Unit`s (`slot`, `when`, `passed`, `mappings`, `block`), and a
config that passes its top-level `[when]` executes them in this order:

1. `[[block]]` entries with `phase = "pre"`, in declaration order
2. the **top-level unit** — the config's own `files` and `[mapped_files]`,
   then its action if the top level carries one
3. `[[block]]` entries with `phase = "during"` — **this is the default
   phase** (changed from `post`)
4. `[[block]]` entries with `phase = "post"`, in declaration order

Units are numbered by `slot` across that whole final order, not per phase, so
the sync loop in `main.py` is a plain walk in slot order with no phase logic
left at execution time. Within one unit, **files sync first, then its action
runs** (`main.py` syncs the unit's owned file groups, then calls
`blocks.apply_unit_action`). A **block** = base keys (`phase`,
`restart_service`) + a `[when]` conditions sub-table + optional `files` + at
most **one action sub-table** whose name selects the action — there is no
`type` key. A block may carry `files`, an action, or both. `files` on a
`[[block]]` entry work exactly like top-level `files`; only the top level
also takes `[mapped_files]` — blocks take `files` only. `[when]` on a block
gates **both** its files and its action.

Full example — a hybrid config (syncs `.ssh`, then fixes its perms; plus a
marker-gated extra block):

```toml
name = "SSH"
files = [".ssh"]

# top-level unit: chmod runs right after .ssh syncs, in the same unit
[when]
os = ["linux", "macos"]
[chmod]
path = "~/.ssh"
recursive = true
dir_mode = "700"
file_mode = "600"

# a second unit (array form, default phase "during"): only with the `paranoid` marker
[[block]]
[block.when]
marker = ["paranoid"]
[block.run]
commands = ["ssh-add -l"]
```

Base scalars (on the block itself):

- `phase` — `pre` | `during` | `post` (default `during`, **changed from
  `post`**): the block's position among `[[block]]` entries, relative to the
  top-level unit's file sync + action.
- `restart_service` — user service bracketed around this block's action
  (**systemctl --user** on linux, **brew services** on macOS; only if active).

Conditions sub-table `[when]` (`conditions.block_passes`; any-of lists; short
keys — the section supplies the context). A unit runs only if every condition
in its `[when]` passes (no file-level inheritance — the top level is itself a
unit):

- `os`, `not_os` — current OS in / not in the list (`hooks.os_kind()`:
  `linux`, `macos`, `windows`, or `android` — a Termux/Android machine is its
  own value, distinct from `linux`). Prefer `not_os = "macos"` over
  `os = ["linux", "windows"]` for "everywhere but macOS": a hardcoded list
  silently drops paths on any OS kind you forgot to enumerate (Android, say),
  while `not_os` only ever excludes what it names.
- `arch` — `platform.machine()` in list.
- `marker`, `not_marker` — every / none of the listed markers set.
- `command` — every listed binary on PATH.
- `gui` — `true` and `MACKUP_HAS_GUI`.
- `exists`, `not_exists` — every / none of the listed paths exist.
- `env` — list → every var set; table → every var equals its value.

Action sub-tables (at most one per block; the key is the action):

- `[copy]` — `from`, `to` (honor `~`, `$VAR`/`${VAR}` from the `MACKUP_*` env, so
  `$MACKUP_BACKUP_DIR/...`, `~/.apps/$MACKUP_ARCH`). File source idempotent
  (unlinks dest first — never writes through a symlink); directory source merges
  (`cp -RpLf src/. dst`, follows symlinks) and is always applied.
- `[chmod]` — roots via `path`/`paths` (`~`/`$VAR`/globs). Octal (`"700"`) or
  symbolic-add (`"+x"`). Either `mode` (the root) **or** `recursive = true` with
  `dir_mode` / `file_mode` per directory / file. Idempotent; missing paths
  skipped.
- `[run]` — `script` (heredoc) or `commands` (list, stops at first failure);
  `shell`. Always executes when its block's conditions pass; must be idempotent.
- `[xml]` — `paths` + `paths_mode`, `select`, `set_attr`, `set_child`,
  `create_missing`, `create_parents`. Cross-platform. Idempotent (no write / no
  restart when already identical).
- `[systemd]` — `service`, `name`, `Environment` (+ `MemoryMax`/`CPUQuota`/
  `Nice`). Gate with `[when]` `os = ["linux"]`.

In the `[[block]]` array, sub-tables are written `[block.when]` /
`[block.<action>]`; at the top level they are just `[when]` / `[<action>]`
(plus `files` / `[mapped_files]`, which only the top level takes).

Configs are processed **sorted by filename** — cross-cutting hooks use numeric
prefixes (`10-`, `40-`). `${VAR}` (non-`MACKUP_*`) in block values resolves from
the environment / a top-level `source_env` list. (The former `~/.bin/.sync-sets`
script and the separate `sets/` directory are superseded by this model.)

**The `<app>-macos` split is gone.** It used to give the macOS variant of an
application its own TOML config file and its own application id, gated by a
top-level `[when] os = "macos"`. All 120 such files were folded back into a
single config with two blocks — one for macOS, one for everything else —
using `not_os` rather than `os = ["linux", "windows"]`:

```toml
# src/mackup_ng/applications/appcode-31.toml
name = "AppCode 3.1"

[[block]]
files = [
    "${MACKUP_XDG_CONFIG}/appCode31",
]
[block.when]
not_os = "macos"

[[block]]
files = [
    "Library/Preferences/appCode31",
]
[block.when]
os = "macos"
```

`os = ["linux", "windows"]` would have worked too, until an Android machine
ran the config: `hooks.os_kind()` reports `android` as its own value, not
`linux`, so a hardcoded list quietly drops that machine's XDG paths while
`not_os = "macos"` still matches it correctly.

`mackup show <app>` prints the resolved file mappings and then a `Units:`
section (`main.py`, the `show` branch): every `[[block]]` entry is listed
unconditionally — `Unit.block` is the raw block dict for each of them, action
or not, passing or not — as `slot N: <action>`, or `slot N: files only` when
the block has no action, with `— conditions not met (...)` appended when its
`[when]` failed. The implicit top-level unit is the one exception: its
`block` is `None` whenever the top level carries no action, so it is left off
`Units:` in that case — even when it declares `files` (already reported
above, under "Configuration files") — and shown only when it does have an
action of its own.

### Config-level conditions (top-level `[when]`)

A top-level `[when]` table is the **config's** condition, evaluated with the
same keys as a block's `[when]` (`os`, `not_os`, `arch`, `marker`,
`not_marker`, `command`, `gui`, `exists`, `not_exists`, `env`). When it does
not hold on this machine the config contributes nothing: no `files`, no
`[mapped_files]`, and no blocks — not the top-level unit's files or action,
not any `[[block]]` entry's files or action.

That is what lets a machine-specific mapping decline to claim its
destination, so an earlier config keeps it:

```toml
# zz-termux-colors-eink.toml — only on e-ink machines
[when]
os = ["android"]
marker = ["eink"]

[mapped_files]
".termux/colors.properties" = ".termux/colors-eink.properties"
```

To gate a single unit's files and/or action rather than the whole config, put
the condition in a `[[block]]` instead:

```toml
[[block]]
[block.when]
os = ["linux"]
[block.chmod]
path = "~/.ssh"
```

**Migration:** a config that combined a top-level `[when]` with `files` used
to sync those files everywhere and gate only its action. Now the file list is
conditional too. Move the condition into `[[block]]` + `[block.when]` if the
old behavior was what you wanted.

**Top-level keys must come before any table header.** TOML assigns a bare
`key = value` line to whichever table was most recently opened above it, not
to the document root. If `files = [...]` is written *after* the `[when]`
header, it parses as `when.files` instead of the config's own `files` — the
config then silently declares no synced files at all. `appsdb.py` warns about
this at load time: an unrecognized key inside `[when]` prints `Warning:
{app}: unrecognized [when] key(s): ...`, and a `[when]` that isn't a table at
all (e.g. `when = "android"`) prints `Warning: {app}: top-level [when] must
be a table, ignoring` and is treated as no conditions. Put every top-level
key (`name`, `files`, `configuration_files`, `mapped_files`, `source_env`)
above the `[when]` header, or in its own table before it.

### dconf (`dconf.py`)

Native dconf backup/restore (Linux/GNOME). Tracked paths are stored as
`$XDG_DATA_HOME/mackup/dconf-backup/*.dconf` dumps (default
`~/.local/share/mackup/dconf-backup/`; file name `org.gnome.terminal.dconf`
<-> path `/org/gnome/terminal/`). On `mackup sync`: the backup-role machine
dumps each path before the file sync; restore-role machines load them after.
Gated off by the `no-dconf` marker. Register a path with
`mackup dconf-add /org/gnome/terminal/`.

## Update check

`mackup sync` ends with `update.check(VERSION)` (`src/mackup_ng/update.py`),
which prints one line when PyPI has a newer release. The network lives in
`fetch_latest` alone; the result is cached in
`$XDG_CACHE_HOME/mackup/update-check.json` for 24 hours. Pre-releases are
ignored (`parse_version` accepts only dot-separated integers). Every failure is
silent, a dry run skips the check entirely, and the `no-update-check` marker
disables it — no fetch, no cache read, no output.
