import contextlib
import json
import logging
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from steam.client import SteamClient
except ImportError:
    SteamClient = None

try:
    import vdf
except ImportError:
    vdf = None

from csf_downloader.core.utils import sanitize_filename

from . import config

logger = logging.getLogger(__name__)


def is_protected(path: str | Path | None) -> bool:
    """
    Check if a directory contains a .archived file.
    Args:
        path: The directory path to check.
    Returns:
        bool: True if a .archived file is found in the directory, False otherwise.
    """
    if not path:
        return False
    p = Path(path)
    if not p.is_dir():
        return False

    return (p / ".archived").exists()


def get_game_dir(
    app_id: str,
    app_name: str,
    build_id: str,
    game_key: str | None = None,
    root_dir: str | Path | None = None,
) -> Path:
    """Calculate the root download directory for a specific build."""
    game_build_dir = get_game_build_dir(app_id, app_name, build_id, game_key=game_key, root_dir=root_dir)
    safe_appname = sanitize_filename(app_name)
    return game_build_dir / safe_appname


def get_game_build_dir(
    app_id: str,
    app_name: str,
    build_id: str,
    game_key: str | None = None,
    root_dir: str | Path | None = None,
) -> Path:
    """Calculate the build-level download directory."""
    game_app_dir = get_game_app_dir(app_id, app_name, game_key=game_key, root_dir=root_dir)
    return game_app_dir / build_id


def get_game_app_dir(
    app_id: str,
    app_name: str,
    game_key: str | None = None,
    root_dir: str | Path | None = None,
) -> Path:
    """Calculate the application-level download root directory."""
    depot_dir = Path(root_dir) if root_dir else config.settings.depot_download_dir
    g_key = game_key or get_game_key(app_name, app_id)
    return depot_dir / g_key


def get_manifest_build_dir(
    app_id: str,
    app_name: str,
    build_id: str,
    game_key: str | None = None,
    root_dir: str | Path | None = None,
) -> Path:
    """
    Calculate the manifest storage directory for a specific build.
    Args:
        app_id: Steam App ID.
        app_name: Steam App Name.
        build_id: Steam Build ID.
        game_key: Optional persistent game_key override.
        root_dir: Optional override for the root manifest storage directory.
    Returns:
        The path to the game's manifest build dir.
    """
    manifest_app_dir = get_manifest_app_dir(app_id, app_name, game_key=game_key, root_dir=root_dir)
    return manifest_app_dir / build_id


def get_manifest_app_dir(
    app_id: str,
    app_name: str,
    game_key: str | None = None,
    root_dir: str | Path | None = None,
) -> Path:
    """
    Calculate the application-level manifest root directory.
    Args:
        app_id: Steam App ID.
        app_name: Steam App Name.
        game_key: Optional persistent game_key override.
        root_dir: Optional override for the root manifest storage directory.
    Returns:
        The path to the game's manifest app dir.
    """
    manifest_dir = Path(root_dir) if root_dir else config.settings.harvested_manifest_dir
    g_key = game_key or get_game_key(app_name, app_id)
    return manifest_dir / g_key


def get_game_key(app_name: str, app_id: str) -> str:
    """
    Generate a consistent filesystem-safe key for a game, based on its Name and App ID.
    Args:
        app_name: Steam App Name.
        app_id: Steam App ID.
    Returns:
        A sanitized key in the format {clean_appname}_{app_id}.
    """
    clean_appname = get_clean_appname(app_name)
    return f"{clean_appname}_{app_id}"


def get_clean_appname(app_name: str) -> str:
    """
    Generate a lowercase, underscored, and strictly ASCII version of the App Name.
    Args:
        app_name: Steam App Name.
    Returns:
        A sanitized string safe for persistent keys.
    """
    safe_appname = sanitize_filename(app_name)
    ascii_name = unicodedata.normalize("NFKD", safe_appname).encode("ascii", "ignore").decode("ascii")
    clean_appname = re.sub(r"[\s_-]+", "_", ascii_name.lower()).strip("_")
    return clean_appname


def search_steam_apps_by_name(query: str) -> list[dict[str, Any]]:
    """
    Searches the Steam Store for a game using Steam's backend search.
    Args:
        query: The search term.
    Returns:
        A list of dictionaries containing app details.
    """
    safe_query = urllib.parse.quote(query)
    url = f"https://store.steampowered.com/api/storesearch/?term={safe_query}&l=english&cc=US"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})

    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode("utf-8"))
                    if data.get("total", 0) > 0:
                        return data.get("items", [])
        except Exception as e:
            logger.error(f"Steam search failed (attempt {attempt + 1}/3): {e}")
            if attempt < 2:
                time.sleep(2**attempt)

    return []


def get_steam_product_info(
    app_id: str, build_id: str | None = None, client: SteamClient | None = None
) -> dict[str, Any] | None:
    """
    Retrieve Steam product info (PICS data) for an App ID.
    Args:
        app_id: Steam App ID.
        build_id: Optional Build ID to filter by.
        client: Optional pre-authenticated SteamClient to reuse.
    Returns:
        Product info dict or None if not found/access denied.
    """
    if not SteamClient:
        return None

    local_client = False
    try:
        if client is None:
            client = SteamClient()
            client.anonymous_login()
            local_client = True

        info = client.get_product_info(apps=[int(app_id)])

        if local_client:
            client.disconnect()

        if not info or "apps" not in info or int(app_id) not in info["apps"]:
            return None

        return parse_steam_product_info(app_id, info["apps"][int(app_id)], build_id)
    except Exception as e:
        logger.debug(f"Failed to retrieve Steam product info: {e}")
        if local_client and client:
            with contextlib.suppress(Exception):
                client.disconnect()
        return None


def get_steam_product_info_multi(appids: list[str], client: SteamClient | None = None) -> dict[str, Any]:
    """
    Retrieve Steam product info (PICS data) for multiple App IDs in a single request.
    Args:
        appids: List of Steam App IDs.
        client: Optional pre-authenticated SteamClient to reuse.
    Returns:
        A mapping of App ID string to product info dict.
    """
    if not SteamClient or not appids:
        return {}

    local_client = False
    try:
        if client is None:
            client = SteamClient()
            client.anonymous_login()
            local_client = True

        info = client.get_product_info(apps=[int(a_id) for a_id in appids])

        if local_client:
            client.disconnect()

        if not info or "apps" not in info:
            return {}

        results = {}
        for app_id in appids:
            appid_int = int(app_id)
            if appid_int in info["apps"]:
                res = parse_steam_product_info(app_id, info["apps"][appid_int])
                if res:
                    results[app_id] = res

        return results

    except Exception as e:
        logger.debug(f"Failed to retrieve Steam product info in batch: {e}")
        if local_client and client:
            with contextlib.suppress(Exception):
                client.disconnect()
        return {}


def parse_steam_product_info(app_id: str, app_data: dict[str, Any], build_id: str | None = None) -> dict[str, Any]:
    """
    Parse raw app data from Steam PICS into a unified schema dictionary.
    Args:
        app_id: Steam App ID.
        app_data: Raw app info data dict from Steam.
        build_id: Optional Build ID to filter by.
    Returns:
        Parsed product info containing App Name, Build ID, Depots, Names, and Configs.
    """
    common = app_data.get("common", {})
    depots = app_data.get("depots", {})
    build_id = build_id or depots.get("branches", {}).get("public", {}).get("buildid")

    res = {
        "appid": app_id,
        "appname": common.get("name"),
        "buildid": str(build_id) if build_id else "0",
        "depots": {},
        "depot_configs": {},
        "depot_names": {},
        "sources": ["steam"],
    }

    for depotid, config_data in depots.items():
        if not depotid.isdigit():
            continue

        manifest = config_data.get("manifests", {}).get("public")
        if manifest:
            res["depots"][depotid] = str(manifest.get("gid") if isinstance(manifest, dict) else manifest)

        res["depot_configs"][depotid] = config_data.get("config", {})
        res["depot_names"][depotid] = config_data.get("name", "Unknown Depot")

    return res


def parse_filter_override(filter_str: str | None) -> dict[str, Any]:
    """
    Parse a CLI filter short-code string.
    Example: os:windows,arch:64,lang:english,+license,-dlc

    Args:
        filter_str: The raw comma-separated filter string.
    Returns:
        A results dictionary compatible with the filtering engine.
    """
    if not filter_str:
        return {}

    filters = {}
    tokens = [t.strip().lower() for t in filter_str.split(",") if t.strip()]

    for token in tokens:
        if ":" in token:
            key, val = token.split(":", 1)
            v_low = val.strip().lower()
            if v_low in ("true", "yes"):
                filters[key] = True
            elif v_low in ("false", "no"):
                filters[key] = False
            else:
                filters[key] = [v.strip() for v in val.split(";") if v.strip()]
        elif token.startswith("+"):
            filters[f"include_{token[1:]}"] = True
        elif token.startswith("-"):
            filters[f"include_{token[1:]}"] = False

    return filters


def _strip_lua_comments(content: str) -> str:
    """Remove `--` Lua comments outside string literals line by line."""
    active_lines: list[str] = []
    for line in content.splitlines():
        in_quote: str | None = None
        escaped = False
        cut_idx = len(line)
        for idx, ch in enumerate(line):
            if escaped:
                escaped = False
            elif in_quote is not None:
                if ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
            elif ch in ('"', "'"):
                in_quote = ch
            elif ch == "-" and idx + 1 < len(line) and line[idx + 1] == "-":
                cut_idx = idx
                break
        stripped = line[:cut_idx].strip()
        if stripped:
            active_lines.append(stripped)
    return "\n".join(active_lines)


def parse_lua_file(filepath: str | Path) -> dict[str, Any]:
    """
    Parse a CSF-generated LUA file and extract metadata (app_id, app_name, depots, keys, tokens).
    Args:
        filepath: Path to the .lua file.
    Returns:
        Parsed metadata including app_id, app_name, depots, keys, tokens.
    """
    data = {"appid": None, "appname": None, "depots": {}, "keys": {}, "tokens": {}}
    if not Path(filepath).exists():
        return data

    try:
        with open(filepath, encoding="utf-8") as f:
            content = f.read()

        name_match = re.search(r"-- Game: (.*)", content)
        if name_match:
            data["appname"] = name_match.group(1).strip()

        active_content = _strip_lua_comments(content)

        # Manifest IDs
        manifest_matches = re.finditer(r"setManifestid\((\d+),\s*\"(\d+)\"", active_content)
        for m in manifest_matches:
            data["depots"][m.group(1)] = {"manifestid": m.group(2)}

        # Decryption Keys
        key_matches = re.finditer(r"addappid\((\d+),\s*\d+,\s*\"([a-fA-F0-9]+)\"", active_content)
        for m in key_matches:
            data["keys"][m.group(1)] = m.group(2)

        # Tokens
        token_matches = re.finditer(r"addtoken\((\d+),\s*\"([^\"]+)\"", active_content)
        for m in token_matches:
            data["tokens"][m.group(1)] = m.group(2)

        # Base App ID: prefer explicit CSF header; otherwise first non-depot addappid,
        # falling back to bare addappid(id) if all IDs also appear in setManifestid.
        header_app_match = re.search(r"--\s*Generated(?:\s+LUA)?\s+for\s+App\s+ID\s+(\d+)\b", content)
        if header_app_match:
            data["appid"] = header_app_match.group(1)
        else:
            all_addappids = [m.group(1) for m in re.finditer(r"addappid\((\d+)(?:\s*,|\s*\))", active_content)]
            non_depot = next((aid for aid in all_addappids if aid not in data["depots"]), None)
            if non_depot:
                data["appid"] = non_depot
            else:
                bare_match = re.search(r"addappid\((\d+)\)", active_content)
                if bare_match:
                    data["appid"] = bare_match.group(1)
    except Exception as e:
        logger.debug(f"Failed to parse LUA metadata: {e}")

    return data


def parse_acf_file(filepath: str | Path) -> dict[str, Any]:
    """
    Parse a Steam AppState ACF file to extract App ID, App Name, and installed depots.
    Args:
        filepath: Path to the .acf file.
    Returns:
        Parsed metadata with app_id, app_name, and depots.
    """
    data = {"appid": None, "appname": None, "depots": {}}
    if not Path(filepath).exists():
        return data

    try:
        with open(filepath, encoding="utf-8") as f:
            content = f.read()

        id_match = re.search(r"\"appid\"\s+\"(\d+)\"", content, re.I)
        if id_match:
            data["appid"] = id_match.group(1)

        name_match = re.search(r"\"name\"\s+\"([^\"]+)\"", content, re.I)
        if name_match:
            data["appname"] = name_match.group(1)

        depot_section = re.search(r"\"InstalledDepots\"\s+\{([^\}]*)\}", content, re.S | re.I)
        if depot_section:
            depot_matches = re.finditer(
                r"\"(\d+)\"\s+\{\s*\"manifest\"\s+\"(\d+)\"",
                depot_section.group(1),
                re.S | re.I,
            )
            for m in depot_matches:
                data["depots"][m.group(1)] = m.group(2)
    except Exception as e:
        logger.debug(f"Failed to parse ACF metadata: {e}")

    return data


def parse_vdf_keys(content: str) -> dict[str, str]:
    """
    Parse a VDF string and extract depot decryption keys recursively.
    Args:
        content: The VDF content to parse.
    Returns:
        A mapping of depot IDs to decryption keys.
    """
    keys = {}
    if not vdf:
        return keys

    try:
        vdf_info = vdf.loads(content)

        def find_keys(d: dict[str, Any], parent_key: str | None = None) -> None:
            if not isinstance(d, dict):
                return

            for k, v in d.items():
                if k == "DecryptionKey" and isinstance(v, str):
                    if parent_key and parent_key.isdigit():
                        keys[parent_key] = v
                    elif k.isdigit():
                        keys[k] = v

                find_keys(v, parent_key=k)

        find_keys(vdf_info)
    except Exception as e:
        logger.debug(f"Failed to parse VDF keys: {e}")

    return keys


def parse_csv_list(val: str | list[Any] | None) -> list[str]:
    """
    Parse a comma-separated string or list into a list of cleaned, lowercase tokens.
    Args:
        val: The raw value to parse.
    Returns:
        A list of cleaned, lowercase tokens.
    """
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip().lower() for x in val if str(x).strip()]
    return [x.strip().lower() for x in str(val).split(",") if x.strip()]
