"""mackup-ng.

Keep your application settings in sync.
A maintained fork of mackup by Laurent Raufaste <http://glop.org/>.
Copyright (C) 2013-2025 Laurent Raufaste, Grigorii Horos.

Usage:
  mackup-ng [options] list
  mackup-ng [options] show <application>
  mackup-ng [options] info <path>...
  mackup-ng [options] init <path>
  mackup-ng [options] sync [<application>...]
  mackup-ng [options] status [<application>...]
  mackup-ng [options] add [--app=<id>] <path>...
  mackup-ng [options] forget [--app=<id>] <path>...
  mackup-ng [options] check
  mackup-ng [options] trash
  mackup-ng [options] diff <path>...
  mackup-ng [options] schedule (enable|disable|status)
  mackup-ng [options] restore <path>...
  mackup-ng [options] hosts
  mackup-ng [options] mark <marker>
  mackup-ng [options] unmark <marker>
  mackup-ng [options] markers
  mackup-ng [options] dconf-add <path>...
  mackup-ng [options] apply
  mackup-ng (-h | --help)

Options:
  -h --help                 Show this screen.
  -f --force                Force every question asked to be answered with "Yes".
  --force-no                Force every question asked to be answered with "No".
  -r --root                 Allow mackup-ng to be run as superuser.
  -n --dry-run              Show steps without executing.
  -v --verbose              Show additional details.
  -c --config-file=<path>   Specify custom config file path.
  --app=<id>                Custom application config to edit [default: local].
  --notify                  Send a desktop notification on conflicts, errors
                            or a sync stopped for confirmation.
  --purge                   Delete trash runs for good (with trash).
  --older-than=<days>       Age of the runs --purge deletes [default: 90].
  --saved                   Diff against the newest saved (trash) version.
  --every=<minutes>         How often the scheduled sync runs [default: 60].
  --version                 Show version.

Modes of action:
 - mackup-ng list: display a list of all supported applications.
 - mackup-ng show: display the details for a supported application.
 - mackup-ng info: report how a path is synced: config, backup copy, last sync
       and whether the two sides still agree.
 - mackup-ng init: set up this machine — write the config pointing at <path>,
       then sync. The backup side wins every contest during this first sync,
       so the default configs of applications you just installed cannot beat
       the settings already in the backup folder.
 - mackup-ng sync: synchronize local and remote config files in both directions.
       Runs each config's action blocks (pre before / post after its file sync).
       Name applications to sync only those.
 - mackup-ng status: show what the next sync would back up, restore, merge
       or delete, and which files changed on both sides (conflicts).
 - mackup-ng add: start syncing a file or folder from your home directory, by
       adding it to a custom application config (local.toml unless --app).
 - mackup-ng forget: stop syncing a path added that way. Files are left alone.
 - mackup-ng check: validate config.toml and every application, ignore and
       marker config; exits non-zero when it finds a problem.
 - mackup-ng trash: list what syncs deleted or replaced (conflict copies);
       with --purge, delete the runs older than --older-than days for good.
 - mackup-ng diff: show how a path differs from its backup copy (or, with
       the --saved option, from the newest version in the trash).
 - mackup-ng schedule: run `sync --notify` periodically (systemd user timer
       on Linux, launchd agent on macOS), or remove / show that schedule.
 - mackup-ng restore: bring a deleted file or a conflict copy back.
 - mackup-ng hosts: list the machines sharing the backup, their mackup-ng
       version and last sync.
 - mackup-ng mark: set a machine-local marker (e.g. backup, low-resource).
 - mackup-ng unmark: remove a machine-local marker.
 - mackup-ng markers: list known and active markers.
 - mackup-ng dconf-add: track and dump dconf path(s), e.g. /org/gnome/terminal/.
 - mackup-ng apply: run every config's action blocks without syncing files.

dconf paths are backed up (dumped) on the backup-role machine and restored
(loaded) on other machines during `mackup sync`, unless the `no-dconf` marker
is set. Dumps live in ~/.local/share/mackup/dconf-backup/.

mackup-ng backs up application data into one folder you choose, set as
storage.backup_dir in config.toml; the same file selects or excludes
applications.

See https://github.com/grigorii-horos/mackup-ng/tree/master/doc for more information.

"""

import os
import sys
import time
from collections import Counter
from typing import Any, NoReturn

from docopt import docopt

from . import (
    blocks,
    conditions,
    conflicts,
    custom,
    dconf,
    deletions,
    hooks,
    hosts,
    ignore,
    info,
    notify,
    recovery,
    schedule,
    status,
    synclog,
    update,
    utils,
)
from . import (
    check as check_cmd,
)
from . import (
    diff as diff_cmd,
)
from . import (
    init as init_cmd,
)
from .application import ApplicationProfile
from .appsdb import ApplicationsDatabase
from .constants import VERSION
from .mackup import Mackup
from .syncplan import build_sync_plan, plan_sync


def header(text: str) -> str:
    return utils.style_text(text, color=utils.AnsiColor.BLUE)


def bold(text: str) -> str:
    return utils.style_text(text, bold=True)


def die(message: str) -> NoReturn:
    """Exit with a red error message (plain when color is disabled)."""
    sys.exit(utils.style_text(message, color=utils.AnsiColor.RED, bold=True))


_HELP_HEADERS = ("Usage:", "Options:", "Modes of action:")


def colorize_help(doc: str) -> str:
    """Bold the section headers and the title line of the --help text."""
    lines: list[str] = []
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped in _HELP_HEADERS or stripped == "mackup-ng.":
            lines.append(bold(line))
        else:
            lines.append(line)
    return "\n".join(lines)


def get_action_label(stats: dict[str, int]) -> str | None:
    """Return a past-tense action label describing what happened."""
    if not any(stats.values()):
        return None

    backed_up = stats.get("backed_up", 0)
    restored = stats.get("restored", 0)
    synchronized = stats.get("synchronized", 0)
    deleted = stats.get("deleted", 0)
    errors = stats.get("errors", 0)
    if errors > 0:
        return "Failed"
    if deleted > 0:
        return "Deleted"
    if backed_up > 0 and restored > 0:
        return "Synchronized"
    if backed_up > 0:
        return "Backed up"
    if restored > 0:
        return "Restored"
    if synchronized > 0:
        return "Synchronized"
    return "Skipped"


def requested_apps(
    app_db: ApplicationsDatabase,
    names: list[str] | None,
) -> set[str] | None:
    """The application ids named on the command line; None when none were."""
    if not names:
        return None
    unknown = sorted(set(names) - app_db.get_app_names())
    if unknown:
        die(f"Unsupported application(s): {', '.join(unknown)}")
    return set(names)


def selected_apps(mckp: Mackup, requested: set[str] | None) -> set[str]:
    """The configs to sync: config.toml's selection, narrowed to a request."""
    selected = mckp.get_apps_to_backup()
    if requested is None:
        return selected
    for name in sorted(requested - selected):
        print(
            utils.colorize_message(
                f"Warning: {name} is not selected for sync in config.toml,"
                " skipping it",
            ),
        )
    return selected & requested


def run_custom_edit(
    args: dict[str, Any],
    app_db: ApplicationsDatabase,
    mckp: Mackup,
    dry_run: bool,
) -> None:
    """`mackup add` / `mackup forget`: edit a custom application config."""
    app_id: str = args["--app"] or custom.DEFAULT_APP
    adding = bool(args["add"])
    failed = False
    for requested_path in args["<path>"]:
        try:
            rel = custom.home_relative(requested_path)
        except custom.EditError as exc:
            print(utils.colorize_message(f"Error: {exc}"))
            failed = True
            continue
        shown = f"~/{rel}"
        if adding:
            if not os.path.lexists(os.path.join(os.environ["HOME"], rel)):
                print(utils.colorize_message(f"Error: {shown} does not exist"))
                failed = True
                continue
            owner = covering_app(app_db, rel)
            if owner is not None and owner[0] != app_id:
                print(
                    utils.colorize_message(
                        f"Skipping {shown}: already synced by {owner[0]}"
                        f" (as ~/{owner[1]})",
                    ),
                )
                continue
        try:
            path = (
                custom.add(app_id, rel, dry_run=dry_run)
                if adding
                else custom.forget(app_id, rel, dry_run=dry_run)
            )
        except custom.EditError as exc:
            hint = ""
            if not adding:
                listed = custom.custom_configs_listing(rel)
                if listed:
                    hint = f" (it is listed by: {', '.join(listed)}; use --app)"
            print(utils.colorize_message(f"Error: {exc}{hint}"))
            failed = True
            continue
        verb = ("Would add" if dry_run else "Added") if adding else (
            "Would forget" if dry_run else "Forgot"
        )
        print(utils.colorize_message(f"{verb} {shown} in {path}"))
    if adding and not dry_run and not failed:
        # Re-read the configs: the application may have just been created.
        if app_id not in mckp.get_apps_to_backup():
            print(
                utils.colorize_message(
                    f"Warning: {app_id} is not selected for sync: add it to"
                    " applications.sync (or remove it from applications.ignore)"
                    " in config.toml",
                ),
            )
        else:
            print("Run `mackup sync` to back it up.")
    if not adding and not dry_run and not failed:
        print("The copy in the backup folder was left in place.")
    if failed:
        sys.exit(1)


def purge_trash(runs: list[recovery.Run], older_than: str, dry_run: bool) -> None:
    """`mackup trash --purge`: delete the old runs for good, after asking."""
    try:
        days = float(older_than)
    except ValueError:
        die(f"--older-than must be a number of days, got {older_than!r}")
    old = recovery.expired(runs, days)
    if not old:
        print(f"Nothing in the trash is older than {older_than} day(s).")
        return
    count = sum(len(run.files) for run in old)
    for run in old:
        print(f"{run.name}  {len(run.files)} file(s), {run.kind}")
    if not dry_run and not utils.confirm(
        f"Delete these {len(old)} run(s), {count} file(s), for good?",
    ):
        die("Nothing was deleted.")
    removed = recovery.purge(old, dry_run)
    verb = "Would delete" if dry_run else "Deleted"
    print(utils.colorize_message(f"{verb} {removed} file(s) from the trash"))


def run_diff(
    args: dict[str, Any],
    mckp: Mackup,
    app_db: ApplicationsDatabase,
) -> bool:
    """`mackup diff`: print the differences; True when there were any."""
    home = os.environ["HOME"]
    backup_root = mckp.mackup_folder
    differs = False
    if args["--saved"]:
        runs = recovery.list_runs(backup_root)
        for requested in args["<path>"]:
            rel = recovery.relative_request(requested, home, backup_root)
            found = recovery.find(runs, rel)
            if found is None:
                print(utils.colorize_message(f"Error: nothing saved for {requested}"))
                differs = True
                continue
            saved = os.path.join(found.run.path, found.side, found.rel)
            base = home if found.side == deletions.HOME else backup_root
            current_label = (
                f"~/{found.rel}" if found.side == deletions.HOME else
                f"<backup>/{found.rel}"
            )
            lines = diff_cmd.compare(
                saved,
                os.path.join(base, found.rel),
                f"saved {found.run.name}/{found.rel}",
                current_label,
            )
            differs = differs or bool(lines)
            print("\n".join(lines) if lines else f"{current_label}: no differences")
        return differs
    pairs, _ = build_sync_plan(app_db, mckp.get_apps_to_backup())
    ctx = info.build_context(
        mckp,
        app_db,
        pairs,
        deletions.load_tombstones(backup_root),
        {},
    )
    globs = ignore.load_globs()
    for requested in args["<path>"]:
        match = info.find_match(requested, ctx)
        if match is None:
            print(
                utils.colorize_message(
                    f"Error: {requested} is not managed by any config",
                ),
            )
            differs = True
            continue
        lines = diff_cmd.compare(
            os.path.join(backup_root, match.source),
            os.path.join(home, match.dest),
            f"<backup>/{match.source}",
            f"~/{match.dest}",
            globs + tuple(app_db.get_ignore_patterns(match.app)),
        )
        differs = differs or bool(lines)
        print("\n".join(lines) if lines else f"~/{match.dest}: no differences")
    return differs


def covering_app(app_db: ApplicationsDatabase, rel: str) -> tuple[str, str] | None:
    """The (app, path) already syncing ``rel`` itself or a folder above it."""
    for app_name in app_db.get_app_order():
        if not app_db.config_enabled(app_name):
            continue
        for local, _backup, _slot in app_db.get_file_mappings(app_name):
            if rel == local or rel.startswith(local + os.sep):
                return app_name, local
    return None


def main() -> None:
    """Main function."""
    # Get the command line arg
    docstring = __doc__
    if not docstring:
        die(
            "Usage information is not available because __doc__ is None. "
            "This can happen when running Python with optimizations (python -OO). "
            "Please run Mackup without -OO to use the command-line interface.",
        )
    assert docstring is not None  # for type narrowing after sys.exit

    # Handle -h/--help ourselves (before docopt) so it can be colorized —
    # docopt would otherwise print the raw docstring and exit.
    if "-h" in sys.argv[1:] or "--help" in sys.argv[1:]:
        print(colorize_help(docstring))
        return

    args: dict[str, Any] = docopt(docstring, version=f"mackup-ng {VERSION}")

    try:
        dispatch(args)
    except SystemExit as exc:
        if args["--notify"] and exc.code not in (0, None):
            notify.send(f"Sync stopped: {utils.strip_ansi(str(exc.code))}")
        raise


def dispatch(args: dict[str, Any]) -> None:
    """Run the command docopt parsed."""

    if args["--force"] and args["--force-no"]:
        die("Options --force and --force-no are mutually exclusive.")

    config_file: str | None = args.get("--config-file")

    if args["init"]:
        # Must run before Mackup(), which reads a config that does not exist
        # yet on the machine `init` is setting up.
        requested = args["<path>"]
        target = requested[0] if isinstance(requested, list) else requested
        init_cmd.write_config(target, args["--dry-run"])
        if args["--dry-run"]:
            # Nothing was written, so there is no config to sync against and
            # no honest preview to give. Say so rather than syncing with
            # whatever a half-built Config would have guessed.
            print(
                utils.colorize_message(
                    "Dry run: nothing written, so the first sync is not"
                    " previewed. Run without -n to set up and sync.",
                ),
            )
            return

    if args["check"]:
        # Before Mackup(): a broken config.toml is something to report here,
        # not a reason to stop.
        problems = check_cmd.run(config_file)
        for problem in problems:
            print(utils.colorize_message(f"Warning: {problem}"))
        if problems:
            die(f"{len(problems)} problem(s) found")
        print(utils.colorize_message("No problems found"))
        return

    mckp: Mackup = Mackup(config_file)
    app_db: ApplicationsDatabase = ApplicationsDatabase()

    def print_app_header(app_name: str, pretty_name: str) -> None:
        if verbose:
            header_str = header("---")
            print(f"\n{header_str} {bold(f'{app_name}: {pretty_name}')} {header_str}")

    def report_config(
        pretty_name: str,
        stats: dict[str, int] | None,
        tally: "blocks.Counter",
    ) -> None:
        """Print ONE summary line for a config: sync outcome + block changes."""
        sync_label = get_action_label(stats) if stats else None
        phrase = blocks.summarize(tally)
        detail = f" ({phrase})" if phrase else ""
        if sync_label and sync_label != "Skipped":
            print(utils.colorize_message(f"{sync_label} {pretty_name}{detail}"))
        elif phrase:
            print(utils.colorize_message(f"Applied {pretty_name}{detail}"))
        elif stats is not None:
            print(utils.colorize_message(f"Skipped {pretty_name}"))

    # If we want to answer mackup with "yes" for each question
    if args["--force"]:
        utils.FORCE_YES = True

    # If we want to answer mackup with "no" for each question
    if args["--force-no"]:
        utils.FORCE_NO = True

    # Allow mackup to be run as root
    if args["--root"]:
        utils.CAN_RUN_AS_ROOT = True

    dry_run: bool = args["--dry-run"]

    verbose: bool = args["--verbose"]

    # mackup list
    if args["list"]:
        # Display the list of supported applications
        mckp.check_for_usable_environment()
        synced = sorted(n for n in app_db.get_app_names() if app_db.app_has_sync(n))
        dash = utils.style_text(" -", color=utils.AnsiColor.GRAY)
        lines = [bold("Supported applications:")]
        lines.extend(
            f"{dash} {utils.style_text(name, color=utils.AnsiColor.CYAN)}"
            for name in synced
        )
        lines.append("")
        lines.append(
            f"{bold(str(len(synced)))} applications supported in mackup-ng v{VERSION}",
        )
        print("\n".join(lines))

    # mackup show <application>
    elif args["show"]:
        mckp.check_for_usable_environment()
        requested_app_name: str = args["<application>"][0]

        # Make sure the app exists
        if requested_app_name not in app_db.get_app_names():
            die(f"Unsupported application: {requested_app_name}")
        dash = utils.style_text(" -", color=utils.AnsiColor.GRAY)
        pretty = utils.style_text(
            app_db.get_name(requested_app_name),
            color=utils.AnsiColor.CYAN,
            bold=True,
        )
        print(f"{bold('Name:')} {pretty}")
        config_ok = app_db.config_enabled(requested_app_name)
        if not config_ok:
            failing_conds = app_db.get_failing_conditions(requested_app_name)
            unmet = ", ".join(
                f"{key}={value}" for key, value in sorted(failing_conds.items())
            )
            print(
                utils.style_text(
                    f"conditions not met on this machine ({unmet})",
                    color=utils.AnsiColor.GRAY,
                ),
            )
        mappings = app_db.get_file_mappings(requested_app_name)
        if mappings:
            # Resolve exactly the plan `sync` would resolve, so the overrides
            # reported here are the overrides that actually happen.
            pairs, _ = build_sync_plan(app_db, mckp.get_apps_to_backup())
            winners = {pair.dest: pair for pair in pairs}
            fanout = Counter(pair.source for pair in pairs)
            print(bold("Configuration files:"))
            for local, backup, _slot in mappings:
                winner = winners.get(local)
                if winner is None:
                    # This config is excluded from sync, so the plan holds no
                    # entry for it — there is nothing to override it either.
                    skipped = utils.style_text(
                        "(not selected for sync)",
                        color=utils.AnsiColor.GRAY,
                    )
                    print(f"{dash} {local} <- {backup} {skipped}")
                    continue
                if winner.source != backup:
                    lost = utils.style_text(
                        f"(overridden by {winner.owner_app})",
                        color=utils.AnsiColor.GRAY,
                    )
                    print(f"{dash} {local} <- {backup} {lost}")
                    continue
                extra = ""
                if fanout[backup] > 1:
                    extra = " " + utils.style_text(
                        f"(fanout: {fanout[backup]} destinations)",
                        color=utils.AnsiColor.GRAY,
                    )
                print(f"{dash} {local} <- {backup}{extra}")
        units = app_db.get_units(requested_app_name)
        listed = [u for u in units if u.block is not None or not u.passed]
        if listed:
            print(bold("Units:"))
            for unit in listed:
                action_name = (
                    blocks.block_action(unit.block)
                    if unit.block is not None
                    else None
                )
                action = (
                    utils.style_text(action_name, color=utils.AnsiColor.CYAN)
                    if action_name is not None
                    else utils.style_text("files only", color=utils.AnsiColor.GRAY)
                )
                if not unit.passed:
                    unit_unmet = conditions.failing({"when": unit.when})
                    detail = ", ".join(
                        f"{k}={v}" for k, v in sorted(unit_unmet.items())
                    )
                    print(
                        f"{dash} slot {unit.slot}: {action} — "
                        + utils.style_text(
                            f"conditions not met ({detail})",
                            color=utils.AnsiColor.GRAY,
                        ),
                    )
                elif not config_ok:
                    # The unit's own [when] holds, but the config-level
                    # [when] does not — nothing here actually runs either.
                    print(
                        f"{dash} slot {unit.slot}: {action} — "
                        + utils.style_text(
                            "conditions not met on this machine",
                            color=utils.AnsiColor.GRAY,
                        ),
                    )
                else:
                    print(f"{dash} slot {unit.slot}: {action}")

    # mackup info <path>...
    elif args["info"]:
        mckp.check_for_usable_environment()
        info_pairs, _ = build_sync_plan(app_db, mckp.get_apps_to_backup())
        info_tombstones = deletions.load_tombstones(mckp.mackup_folder)
        info_ctx = info.build_context(
            mckp,
            app_db,
            info_pairs,
            info_tombstones,
            synclog.read(),
        )
        unmanaged = False
        for index, requested_path in enumerate(args["<path>"]):
            if index:
                print()
            lines, managed = info.report(requested_path, info_ctx)
            print("\n".join(lines))
            unmanaged = unmanaged or not managed
        if unmanaged:
            # An unmanaged path is a question mackup cannot answer, so scripts
            # asking "is this file synced?" get a non-zero answer.
            sys.exit(1)

    # mackup sync
    elif args["sync"] or args["init"]:
        mckp.check_for_usable_backup_env()

        role = hooks.machine_role()
        dconf_enabled = not hooks.has_marker("no-dconf")
        # `mackup sync <app>...` syncs (and runs the blocks of) only those
        # configs; dconf belongs to no config, so a partial run leaves it be.
        requested = requested_apps(app_db, args["<application>"])

        # On the source machine, dump tracked dconf paths so they get synced out.
        if role == "backup" and dconf_enabled and requested is None:
            dconf.dump_all(dry_run)

        # Per config (sorted by id): pre-blocks -> file sync -> post-blocks,
        # then ONE summary line per config. Iterate ALL configs so block-only
        # files (hooks) run too; file sync is limited to selected configs.
        # The sync plan itself is resolved ONCE, globally, across every
        # selected app (in config read order), so an override in one config
        # can displace a pair declared by another.
        to_backup = selected_apps(mckp, requested)
        plan = plan_sync(mckp, app_db, to_backup, prefer_backup=bool(args["init"]))
        groups = plan.groups
        groups_by_slot = plan.groups_by_slot
        active_groups = plan.active_groups
        snapshot = plan.snapshot
        deletion_plan = plan.deletion_plan
        home = os.environ["HOME"]
        backup_root = mckp.mackup_folder

        if verbose:
            for eviction in plan.evictions:
                print(
                    utils.colorize_message(
                        f"{eviction.evicted.dest} <- {eviction.evicted.source} "
                        f"({eviction.evicted.owner_app}) evicted by "
                        f"{eviction.winner.owner_app}",
                    ),
                )
            reported_orphans = set(plan.orphans)
            for orphan in plan.orphans:
                print(
                    utils.colorize_message(
                        f"{orphan} has no destination, left untouched",
                    ),
                )
            # A gated-out config's sources never entered the plan above (they
            # were never candidate pairs), so they cannot show up as evicted
            # orphans. They are an ordinary orphan all the same, unless some
            # other (enabled) config still claims the same source.
            for app_name in sorted(app_db.get_app_names()):
                if app_name not in to_backup or not app_db.app_has_sync(app_name):
                    continue
                if app_db.config_enabled(app_name):
                    continue
                for _local, backup, _slot in app_db.get_file_mappings(app_name):
                    if backup in groups or backup in reported_orphans:
                        continue
                    reported_orphans.add(backup)
                    print(
                        utils.colorize_message(
                            f"{backup} has no destination, left untouched",
                        ),
                    )

        doomed = deletions.victim_count(deletion_plan)
        risks = deletions.risks(deletion_plan, home)
        if doomed > deletions.CONFIRM_THRESHOLD or risks:
            for deletion in deletion_plan:
                print(utils.colorize_message(deletions.describe(deletion)))
            for risk in risks:
                print(utils.colorize_message(f"Warning: {risk}"))
            if not utils.confirm(
                f"{doomed} file(s) were deleted on this or another machine and "
                "will be moved to the backup trash. Continue?",
            ):
                die(
                    "Sync aborted, nothing was changed. Restore the files (or"
                    " `touch` the local copies to keep them), or re-run with"
                    " --force to delete them.",
                )
        deletion_stats = deletions.execute(
            deletion_plan,
            backup_root,
            dry_run,
            verbose,
        )

        log_entries: dict[str, dict] = {}
        conflicts_dir = conflicts.run_dir(backup_root)
        total_conflicts = 0
        total_errors = 0
        for app_name in sorted(app_db.get_app_names()):
            if requested is not None and app_name not in requested:
                continue
            if not app_db.config_enabled(app_name):
                if verbose:
                    print(
                        utils.colorize_message(
                            f"{app_name}: conditions not met on this machine",
                        ),
                    )
                continue
            env_files = app_db.get_env_files(app_name)
            pretty_name = app_db.get_name(app_name)
            units = app_db.get_units(app_name)

            tally: Counter = Counter()
            pending_starts: set[str] = set()
            stats: dict[str, int] | None = None
            syncing = app_name in to_backup and app_db.app_has_sync(app_name)
            if syncing:
                stats = ApplicationProfile.new_stats()
                # The config being synced adds its own ignores on top of the
                # global ignore files.
                app = ApplicationProfile(
                    mckp,
                    dry_run,
                    verbose,
                    ignore.load_globs() + tuple(app_db.get_ignore_patterns(app_name)),
                    # `init` is the first sync on this machine: the backup
                    # outranks whatever the freshly installed applications
                    # have just written into $HOME.
                    prefer_backup=bool(args["init"]),
                    snapshot=snapshot,
                    conflicts_dir=conflicts_dir,
                )
                header_printed = False

            try:
                for unit in units:
                    if not unit.passed:
                        continue
                    owned = groups_by_slot.get((app_name, unit.slot), [])
                    if syncing and owned and stats is not None:
                        if not header_printed:
                            print_app_header(app_name, pretty_name)
                            header_printed = True
                        for source, dests in owned:
                            group_stats = app.sync_group(source, dests)
                            for key, value in group_stats.items():
                                stats[key] += value
                            # What `mackup info` reports as the last sync of a
                            # destination: the outcome of the group it belongs to.
                            group_label = get_action_label(group_stats)
                            if group_label is not None:
                                now = time.time()
                                for dest in dests:
                                    log_entries[dest] = {
                                        "ts": now,
                                        "action": group_label,
                                        "source": source,
                                    }
                    if unit.block is not None:
                        tally += blocks.apply_unit_action(
                            unit.block,
                            env_files,
                            dry_run,
                            pending_starts,
                        )
            finally:
                blocks.flush_pending_starts(pending_starts)

            report_config(pretty_name, stats, tally)
            if stats is not None:
                total_conflicts += stats["conflicts"]
                total_errors += stats["errors"]

        if deletion_stats["deleted"]:
            verb = "Would delete" if dry_run else "Deleted"
            print(
                utils.colorize_message(
                    f"{verb} {deletion_stats['deleted']} file(s), moved to "
                    f"{os.path.join(backup_root, deletions.TRASH_DIRNAME)}",
                ),
            )
        if total_conflicts:
            where = (
                "would be kept in" if dry_run else "kept in"
            )
            print(
                utils.colorize_message(
                    f"Warning: {total_conflicts} conflict(s): the older edits"
                    f" are {where} {conflicts_dir} — `mackup trash` lists them,"
                    " `mackup restore <path>` brings one back",
                ),
            )
        if deletion_stats["errors"]:
            # Without this the run would report success while a deleted file
            # is still sitting on disk.
            print(
                utils.colorize_message(
                    f"Failed to delete {deletion_stats['errors']} file(s)",
                ),
            )

        # A dry run reports what would happen, so it records nothing.
        if not dry_run:
            synclog.record(log_entries)
            for source, (dests, globs) in active_groups.items():
                deletions.refresh_snapshot(
                    snapshot,
                    backup_root,
                    home,
                    source,
                    dests,
                    globs=globs,
                )
            deletions.save_snapshot(snapshot)
            hosts.record(backup_root, VERSION)

        # On consumer machines, load the synced dconf dumps into dconf.
        if role == "restore" and dconf_enabled and requested is None:
            dconf.load_all(dry_run)

        for warning in hosts.warnings(backup_root, VERSION):
            print(utils.colorize_message(warning))

        if args["--notify"]:
            problems = []
            if total_conflicts:
                problems.append(f"{total_conflicts} conflict(s), see `mackup trash`")
            errors = total_errors + deletion_stats["errors"]
            if errors:
                problems.append(f"{errors} error(s)")
            if problems:
                notify.send("Sync finished with " + ", ".join(problems))

        # Last thing in a real run: one line if a newer release is out. A dry
        # run stays side-effect free, so it neither fetches nor writes a cache.
        if not dry_run:
            notice = update.check(VERSION, verbose=verbose)
            if notice:
                print(utils.colorize_message(notice))

    # mackup status [<application>...]
    # (`schedule status` sets "status" too: it is handled further down.)
    elif args["status"] and not args["schedule"]:
        mckp.check_for_usable_environment()
        to_check = selected_apps(
            mckp,
            requested_apps(app_db, args["<application>"]),
        )
        plan = plan_sync(mckp, app_db, to_check)
        print("\n".join(status.render(status.collect(mckp, app_db, plan))))

    # mackup add / forget [--app=<id>] <path>...
    elif args["add"] or args["forget"]:
        mckp.check_for_usable_environment()
        run_custom_edit(args, app_db, mckp, dry_run)

    # mackup hosts
    elif args["hosts"]:
        mckp.check_for_usable_environment()
        print("\n".join(hosts.report(mckp.mackup_folder, VERSION)))

    # mackup trash
    elif args["trash"]:
        mckp.check_for_usable_environment()
        runs = recovery.list_runs(mckp.mackup_folder)
        if args["--purge"]:
            purge_trash(runs, args["--older-than"], dry_run)
        else:
            print("\n".join(recovery.report(runs, verbose)))

    # mackup diff [--saved] <path>...
    elif args["diff"]:
        mckp.check_for_usable_environment()
        if run_diff(args, mckp, app_db):
            sys.exit(1)

    # mackup schedule (enable|disable|status)
    elif args["schedule"]:
        try:
            minutes = int(args["--every"])
            timer = schedule.plan_for_this_machine(minutes)
            if args["enable"]:
                lines = schedule.enable(timer, dry_run)
            elif args["disable"]:
                lines = schedule.disable(timer, dry_run)
            else:
                lines = schedule.status(timer)
        except ValueError:
            die(f"--every must be a number of minutes, got {args['--every']!r}")
        except schedule.ScheduleError as exc:
            die(f"Error: {exc}")
        print("\n".join(lines))
        if args["enable"] and not dry_run:
            print(f"mackup-ng will sync every {minutes} minute(s).")

    # mackup restore <path>...
    elif args["restore"]:
        mckp.check_for_usable_environment()
        runs = recovery.list_runs(mckp.mackup_folder)
        home = os.environ["HOME"]
        missing = False
        for requested_path in args["<path>"]:
            rel = recovery.relative_request(requested_path, home, mckp.mackup_folder)
            found = recovery.find(runs, rel)
            if found is None:
                print(
                    utils.colorize_message(
                        f"Error: nothing saved for {requested_path} in the trash",
                    ),
                )
                missing = True
                continue
            _count, lines = recovery.restore(
                found,
                mckp.mackup_folder,
                home,
                dry_run=dry_run,
            )
            for line in lines:
                print(utils.colorize_message(line))
            if found.side == deletions.BACKUP and not dry_run:
                print("Run `mackup sync` to bring it back to this machine too.")
            # The run it came from may now hold less (or nothing): re-read it.
            runs = recovery.list_runs(mckp.mackup_folder)
        if missing:
            sys.exit(1)

    # mackup mark <marker> / unmark <marker> / markers
    elif args["mark"] or args["unmark"] or args["markers"]:
        if args["markers"]:
            print(hooks.markers_report())
        else:
            marker_name: str = args["<marker>"]
            if not hooks.valid_marker_name(marker_name):
                die(
                    f"Invalid marker name: {marker_name!r} "
                    "(allowed: A-Z a-z 0-9 . _ -)",
                )
            if args["mark"]:
                hooks.set_marker(marker_name)
                known = hooks.load_marker_defs().get(marker_name)
                label = known.get("name") if known else None
                suffix = f" — {label}" if label else " (custom)"
                print(
                    utils.colorize_message(
                        f"Backed up marker '{marker_name}'{suffix}",
                    ),
                )
            else:
                hooks.unset_marker(marker_name)
                print(utils.colorize_message(f"Deleted marker '{marker_name}'"))

    # mackup dconf-add <path>...
    elif args["dconf-add"]:
        exit_code = dconf.add(args["<path>"], dry_run)
        if exit_code != 0:
            die(
                "No valid dconf path. Example: mackup dconf-add /org/gnome/terminal/",
            )

    # mackup apply — run every config's action blocks, without syncing files
    elif args["apply"]:
        mckp.check_for_usable_environment()
        for app_name in sorted(app_db.get_app_names()):
            if not app_db.config_enabled(app_name):
                continue
            env_files = app_db.get_env_files(app_name)
            tally = Counter()
            pending_starts = set()
            try:
                for unit in app_db.get_units(app_name):
                    if not unit.passed or unit.block is None:
                        continue
                    tally += blocks.apply_unit_action(
                        unit.block,
                        env_files,
                        dry_run,
                        pending_starts,
                    )
            finally:
                blocks.flush_pending_starts(pending_starts)
            phrase = blocks.summarize(tally)
            if phrase:
                print(
                    utils.colorize_message(
                        f"Applied {app_db.get_name(app_name)} ({phrase})",
                    ),
                )
