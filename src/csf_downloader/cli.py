import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any

from csf_downloader.core.helpers import (
    get_steam_product_info,
    parse_filter_override,
    search_steam_apps_by_name,
)
from csf_downloader.core.logger import setup_logger
from csf_downloader.core.utils import enable_ansi_utf8
from csf_downloader.services.collection import CollectionManager

enable_ansi_utf8()

logger = logging.getLogger(__name__)


# --- CLI Argument Parser Setup ---


def setup_parser() -> argparse.ArgumentParser:
    """Configure the subcommand structure for the CSF Downloader CLI."""
    parser = argparse.ArgumentParser(description="CSF Downloader")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose (DEBUG) logging")

    sub = parser.add_subparsers(dest="mode", required=True)

    # Game Meta & Search
    p_game = sub.add_parser("game", help="Steam metadata and store search")
    tg_game = p_game.add_mutually_exclusive_group(required=True)
    tg_game.add_argument("-a", "--app-id", help="Steam App ID")
    tg_game.add_argument("-q", "--query", help="Search string to find a game's App ID")

    # Scan/Rebuild
    sub.add_parser("scan", help="Rebuild collection from disk")

    # Show Status
    p_status = sub.add_parser("status", help="Show collection status")
    p_status.add_argument("-a", "--app-id", help="Filter by Steam App ID")

    # Add Game
    p_add = sub.add_parser("add", help="Add game to collection")
    p_add.add_argument("-a", "--app-id", required=True, help="Steam App ID")

    # Update Builds
    p_update = sub.add_parser("update", help="Poll Steam for new builds")
    tg_update = p_update.add_mutually_exclusive_group(required=True)
    tg_update.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_update.add_argument("--all", action="store_true", help="Poll for all games")

    # Remove Game
    p_remove = sub.add_parser("remove", help="Remove game from collection")
    tg_remove = p_remove.add_mutually_exclusive_group(required=True)
    tg_remove.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_remove.add_argument("--all", action="store_true", help="Process all games")

    rg_remove = p_remove.add_mutually_exclusive_group()
    rg_remove.add_argument("-b", "--build-id", help="Target Build ID to untrack")
    rg_remove.add_argument("-k", "--keep", type=int, help=argparse.SUPPRESS)

    p_remove.add_argument("--manifests", action="store_true", help="Remove manifests")
    p_remove.add_argument("--depots", action="store_true", help="Remove depots")
    p_remove.add_argument("--entry", action="store_true", help="Remove from collection.json")
    p_remove.add_argument(
        "--purge",
        "--complete",
        dest="complete",
        action="store_true",
        help="Purge disk artifacts (manifests and depots) as well as collection entry",
    )
    p_remove.add_argument(
        "-fo",
        "--force",
        action="store_true",
        help="Force removal (bypass confirmation)",
    )

    # Purge Game or Build (Permanently delete all files, archive markers, and collection tracking)
    p_purge = sub.add_parser("purge", help="Permanently delete all files, archive markers, and collection tracking")
    tg_purge = p_purge.add_mutually_exclusive_group(required=True)
    tg_purge.add_argument("-a", "--app-id", help="Target specific Steam App ID")
    tg_purge.add_argument("--all", action="store_true", help="Process all games in collection")
    p_purge.add_argument("-b", "--build-id", help="Target specific Build ID to purge")
    p_purge.add_argument(
        "-fo",
        "--force",
        action="store_true",
        help="Force purge (bypass confirmation)",
    )

    # Delete Payload (Delete manifest/depot payload files for a build, preserving .archived and collection tracking)
    p_delete = sub.add_parser(
        "delete", help="Delete payload files for a build (preserves .archived and collection tracking)"
    )
    p_delete.add_argument("-a", "--app-id", required=True, help="Steam App ID")
    p_delete.add_argument("-b", "--build-id", required=True, help="Steam Build ID")
    p_delete.add_argument("--manifests", action="store_true", help="Delete manifest files")
    p_delete.add_argument("--depots", action="store_true", help="Delete depot files")
    p_delete.add_argument(
        "-fo",
        "--force",
        action="store_true",
        help="Force delete (bypass confirmation)",
    )

    # Manifests Orchestration
    p_manifests = sub.add_parser("manifests", help="Manage collection manifests")
    sub_manifests = p_manifests.add_subparsers(dest="manifests_action", required=True)

    # - Harvest manifests
    p_harvest = sub_manifests.add_parser("harvest", help="Harvest missing manifests")

    tg_harvest = p_harvest.add_mutually_exclusive_group(required=True)
    tg_harvest.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_harvest.add_argument("-mi", "--missing", action="store_true", help="Process missing games")
    tg_harvest.add_argument("-un", "--unhealthy", action="store_true", help="Process unhealthy games")
    tg_harvest.add_argument("--all", action="store_true", help="Process all games")

    p_harvest.add_argument(
        "-s",
        "--source",
        choices=["all", "github", "manifesthub", "hubcapdb", "ryuu", "manual"],
        default="all",
    )
    p_harvest.add_argument("-fi", "--filters", help="Filter overrides (e.g. os:windows,lang:english)")
    p_harvest.add_argument("-fo", "--force", action="store_true", help="Force re-harvest")

    # - Filter manifests
    p_filter = sub_manifests.add_parser("filter", help="Re-apply filters")

    tg_filter = p_filter.add_mutually_exclusive_group(required=True)
    tg_filter.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_filter.add_argument("-ha", "--harvested", action="store_true", help="Process harvested manifests")
    tg_filter.add_argument("-un", "--unhealthy", action="store_true", help="Process unhealthy games")
    tg_filter.add_argument("--all", action="store_true", help="Process all games")

    p_filter.add_argument("-b", "--build-id", help="Target specific Build ID")
    p_filter.add_argument("-fi", "--filters", help="Filter overrides (e.g. os:windows,lang:english)")
    p_filter.add_argument("-fo", "--force", action="store_true", help="Force re-filter")

    # Depots Orchestration
    p_depots = sub.add_parser("depots", help="Manage collection depots")
    sub_depots = p_depots.add_subparsers(dest="depots_action", required=True)

    # - Download depots
    p_download = sub_depots.add_parser("download", help="Download collection depots")

    tg_download = p_download.add_mutually_exclusive_group(required=True)
    tg_download.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_download.add_argument("-mi", "--missing", action="store_true", help="Process missing games")
    tg_download.add_argument("-un", "--unhealthy", action="store_true", help="Process unhealthy games")
    tg_download.add_argument("--all", action="store_true", help="Process all games")

    p_download.add_argument("-b", "--build-id", help="Target specific Build ID")
    p_download.add_argument("-fo", "--force", action="store_true", help="Force re-download")

    # - Verify depots
    p_verify = sub_depots.add_parser("verify", help="Verify collection depots")

    tg_verify = p_verify.add_mutually_exclusive_group(required=True)
    tg_verify.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_verify.add_argument("-do", "--downloaded", action="store_true", help="Process downloaded depots")
    tg_verify.add_argument("-un", "--unhealthy", action="store_true", help="Process unhealthy games")
    tg_verify.add_argument("--all", action="store_true", help="Process all games")

    p_verify.add_argument("-b", "--build-id", help="Target specific Build ID")
    p_verify.add_argument("-c", "--clean", action="store_true", help="Delete corrupt files")
    p_verify.add_argument("-p", "--prune", action="store_true", help="Delete orphaned files")
    p_verify.add_argument("-fo", "--force", action="store_true", help="Force re-verification")

    # Full Pipeline
    p_pull = sub.add_parser("pull", help="Run full pipeline (update -> manifest -> download -> verify)")

    tg_pull = p_pull.add_mutually_exclusive_group(required=True)
    tg_pull.add_argument("-a", "--app-id", help="Target specific App ID")
    tg_pull.add_argument("-mi", "--missing", action="store_true", help="Process missing games")
    tg_pull.add_argument("-un", "--unhealthy", action="store_true", help="Process unhealthy games")
    tg_pull.add_argument("--all", action="store_true", help="Process all games")

    p_pull.add_argument(
        "-s",
        "--source",
        choices=["all", "github", "manifesthub", "hubcapdb", "ryuu"],
        default="all",
    )
    p_pull.add_argument("-fi", "--filters", help="Filter overrides")
    p_pull.add_argument("-fo", "--force", action="store_true", help="Force refresh")

    # Clean (archive old manifests, delete old unarchived depots)
    p_clean = sub.add_parser("clean", help="Archive old manifests and delete old unarchived depots")
    tg_clean = p_clean.add_mutually_exclusive_group(required=True)
    tg_clean.add_argument("-a", "--app-id", help="Steam App ID")
    tg_clean.add_argument("--all", action="store_true", help="Clean all tracked games")
    p_clean.add_argument("-b", "--build-id", help="Target specific Build ID")
    p_clean.add_argument(
        "-c",
        "--clean-after",
        dest="clean_after",
        type=int,
        default=None,
        help="Keep newest N healthy builds active (default: CLEAN_BUILDS_AFTER or 1)",
    )
    p_clean.add_argument(
        "-p",
        "--purge-after",
        dest="purge_after",
        type=int,
        default=None,
        help="Permanently purge builds older than M healthy builds (default: PURGE_BUILDS_AFTER or 0)",
    )
    p_clean.add_argument(
        "-fo",
        "--force",
        action="store_true",
        help="Force clean without confirmation",
    )

    # Archive / Unarchive (.archived protection)
    for _cmd, _help in (
        ("archive", "Archive manifests/depots for a build (write .archived markers)"),
        ("unarchive", "Remove .archived markers from a build (return to active lifecycle)"),
    ):
        p_keep = sub.add_parser(_cmd, help=_help)
        p_keep.add_argument("-a", "--app-id", required=True, help="Steam App ID")
        p_keep.add_argument("-b", "--build-id", help="Target specific Build ID (default: all builds of the game)")
        p_keep.add_argument("--manifests", action="store_true", help="Only target manifest dirs")
        p_keep.add_argument("--depots", action="store_true", help="Only target depot dirs")

    return parser


# --- Handlers & Execution ---


def _normalize_ids(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """Return (app_id, build_id) normalized to str, honoring None."""
    a_id = getattr(args, "app_id", None)
    b_id = getattr(args, "build_id", None)
    return (str(a_id) if a_id is not None else None, str(b_id) if b_id is not None else None)


def _handle_game(args: argparse.Namespace) -> Any:
    """Handle the game meta/search subcommand."""
    if getattr(args, "query", None):
        items = search_steam_apps_by_name(args.query)
        if args.json:
            return items
        if items:
            for item in items:
                print(f"[{item['id']}] {item['name']}")
        else:
            print("No games found.")
        return None

    res = get_steam_product_info(args.app_id)
    if res and not args.json:
        print(json.dumps(res, indent=2))
    elif not res and not args.json:
        print("Failed", file=sys.stderr)
    return res


def _handle_status(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Show the collection status table."""
    a_id, _ = _normalize_ids(args)
    return mgr.status(app_id=a_id)


def _handle_scan(mgr: CollectionManager) -> Any:
    """Rebuild collection.json from disk."""
    return mgr.scan()


def _handle_add(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Add a game to the collection."""
    return mgr.add(args.app_id)


async def _handle_update(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Poll Steam for new builds."""
    a_id, _ = _normalize_ids(args)
    return await mgr.update(app_id=a_id)


def _handle_remove(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Remove games, builds, or artifacts from the collection."""
    a_id, b_id = _normalize_ids(args)
    if args.complete and not args.force:
        msg = f"for App ID {a_id}" if a_id else "for all games"
        conf = input(
            f"\nPermanently delete all files and tracking data {msg}? This action cannot be undone. Proceed? (y/n): "
        )
        if conf.lower().strip() != "y":
            print("Aborting")
            return None

    return mgr.remove(
        app_id=a_id,
        build_id=b_id,
        keep=args.keep,
        manifests=args.manifests,
        depots=args.depots,
        entry=args.entry,
        complete=args.complete,
    )


def _handle_purge(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Permanently delete all files, archive markers, and collection tracking."""
    a_id, b_id = _normalize_ids(args)
    if not args.force:
        if b_id:
            msg = f"for build {b_id} of App ID {a_id}"
        elif a_id:
            msg = f"for App ID {a_id}"
        else:
            msg = "for all games"
        conf = input(
            f"\nPermanently delete all files and tracking data {msg}? This action cannot be undone. Proceed? (y/n): "
        )
        if conf.lower().strip() != "y":
            print("Aborting")
            return None

    if getattr(args, "all", False):
        coll = mgr.status() or {}
        results = []
        for entry in coll.values():
            app_id = entry.get("app_id")
            if app_id:
                results.append(mgr.purge(app_id))
        return results

    return mgr.purge(app_id=a_id, build_id=b_id)


def _handle_delete(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Delete payload files for a build (preserves .archived and collection tracking)."""
    a_id, b_id = _normalize_ids(args)
    manifests = getattr(args, "manifests", False)
    depots = getattr(args, "depots", False)
    if not manifests and not depots:
        manifests = depots = True

    dims = []
    if manifests:
        dims.append("manifests")
    if depots:
        dims.append("depots")
    dim_str = " + ".join(dims)

    if not args.force:
        conf = input(
            f"\nDelete {dim_str} files for build {b_id} of App ID {a_id}? "
            "This action will retain tracking data. Proceed? (y/n): "
        )
        if conf.lower().strip() != "y":
            print("Aborting")
            return None

    return mgr.delete_artifacts(app_id=a_id, build_id=b_id, manifests=manifests, depots=depots)


async def _handle_manifests(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Handle the manifests subcommands (harvest / filter)."""
    a_id, b_id = _normalize_ids(args)
    filters = parse_filter_override(args.filters) if args.filters else None

    if args.manifests_action == "harvest":
        return await mgr.harvest(
            app_id=a_id,
            source=args.source,
            filters=filters,
            missing=args.missing,
            unhealthy=args.unhealthy,
            force=args.force,
        )

    return await mgr.filter(
        app_id=a_id,
        build_id=b_id,
        filters=filters,
        harvested=args.harvested,
        unhealthy=args.unhealthy,
        force=args.force,
    )


def _handle_depots(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Handle the depots subcommands (download / verify)."""
    a_id, b_id = _normalize_ids(args)

    if args.depots_action == "download":
        return mgr.download(
            app_id=a_id,
            build_id=b_id,
            missing=args.missing,
            unhealthy=args.unhealthy,
            force=args.force,
        )

    return mgr.verify(
        app_id=a_id,
        build_id=b_id,
        downloaded=args.downloaded,
        unhealthy=args.unhealthy,
        clean=args.clean,
        prune=args.prune,
        force=args.force,
    )


async def _handle_pull(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Run the full pipeline (update -> manifest -> download -> verify)."""
    a_id, _ = _normalize_ids(args)
    return await mgr.pull(
        app_id=a_id,
        source=args.source,
        filters=parse_filter_override(args.filters) if args.filters else None,
        missing=args.missing,
        unhealthy=args.unhealthy,
        force=args.force,
    )


def _handle_clean(args: argparse.Namespace, mgr: CollectionManager) -> Any:
    """Handle clean command: archive old manifests, delete unarchived depots, and optionally purge older builds."""
    a_id, b_id = _normalize_ids(args)
    clean_after = getattr(args, "clean_after", None)
    if clean_after is None:
        clean_after = int(os.getenv("CLEAN_BUILDS_AFTER", "1"))

    purge_after = getattr(args, "purge_after", None)
    if purge_after is None:
        purge_after = int(os.getenv("PURGE_BUILDS_AFTER", "0"))

    if purge_after > 0 and purge_after <= clean_after:
        print(f"Error: --purge-after ({purge_after}) must be greater than --clean-after ({clean_after})")
        return None

    if not args.force:
        if a_id and b_id:
            prompt = (
                f"Clean Build {b_id} for App ID {a_id}? This will archive manifests "
                "and delete unarchived depots. Proceed? [y/N]: "
            )
        elif a_id:
            if purge_after > 0:
                prompt = (
                    f"Clean old builds for App ID {a_id}? This will archive manifests and delete unarchived depots "
                    f"older than the newest {clean_after} healthy builds, and permanently purge all files and tracking "
                    f"older than the newest {purge_after} healthy builds. Proceed? [y/N]: "
                )
            else:
                prompt = (
                    f"Clean old builds for App ID {a_id}? This will archive manifests and delete unarchived depots "
                    f"older than the newest {clean_after} healthy builds. Proceed? [y/N]: "
                )
        else:
            if purge_after > 0:
                prompt = (
                    "Clean old builds for all games? This will archive manifests and delete unarchived depots "
                    f"older than the newest {clean_after} healthy builds, and permanently purge all files and tracking "
                    f"older than the newest {purge_after} healthy builds for all games. Proceed? [y/N]: "
                )
            else:
                prompt = (
                    "Clean old builds for all games? This will archive manifests and delete unarchived depots "
                    f"older than the newest {clean_after} healthy builds for all games. Proceed? [y/N]: "
                )

        if input(prompt).strip().lower() not in ("y", "yes"):
            print("Aborting")
            return None

    return mgr.clean(app_id=a_id, clean_after=clean_after, purge_after=purge_after, build_id=b_id)


def _handle_archive(args: argparse.Namespace, mgr: CollectionManager, keep: bool) -> Any:
    """Archive/unarchive build artifacts via .archived markers."""
    a_id, b_id = _normalize_ids(args)
    both = not (args.manifests or args.depots)
    manifests = both or args.manifests
    depots = both or args.depots
    if keep:
        return mgr.archive(app_id=a_id, build_id=b_id, manifests=manifests, depots=depots)
    return mgr.unarchive(app_id=a_id, build_id=b_id, manifests=manifests, depots=depots)


async def main() -> None:
    """Parse CLI arguments and dispatch to the requested handler."""
    parser = setup_parser()
    args = parser.parse_args()
    setup_logger(verbose=args.verbose)

    a_id, b_id = _normalize_ids(args)
    if b_id and not a_id:
        parser.error("argument -b/--build-id is only allowed when -a/--app-id is specified")

    mgr = CollectionManager(verbose=not args.json)
    res = None

    if args.mode == "game":
        res = _handle_game(args)
    elif args.mode == "status":
        res = _handle_status(args, mgr)
    elif args.mode == "scan":
        res = _handle_scan(mgr)
    elif args.mode == "add":
        res = _handle_add(args, mgr)
    elif args.mode == "update":
        res = await _handle_update(args, mgr)
    elif args.mode == "remove":
        res = _handle_remove(args, mgr)
    elif args.mode == "purge":
        res = _handle_purge(args, mgr)
    elif args.mode == "delete":
        res = _handle_delete(args, mgr)
    elif args.mode == "manifests":
        res = await _handle_manifests(args, mgr)
    elif args.mode == "depots":
        res = _handle_depots(args, mgr)
    elif args.mode == "pull":
        res = await _handle_pull(args, mgr)
    elif args.mode == "clean":
        res = _handle_clean(args, mgr)
    elif args.mode == "archive":
        res = _handle_archive(args, mgr, True)
    elif args.mode == "unarchive":
        res = _handle_archive(args, mgr, False)

    if args.json and res is not None:
        print(json.dumps(res, indent=2))


def entrypoint() -> None:
    """Synchronous console-script wrapper around the async CLI."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted")
        sys.exit(130)
    except Exception as e:
        logger.exception(f"Fatal error occurred: {e}")
        sys.exit(1)


if __name__ == "__main__":
    entrypoint()
