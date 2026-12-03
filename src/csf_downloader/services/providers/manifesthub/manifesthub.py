import asyncio
import logging
from pathlib import Path
from typing import Any

import aiohttp

from csf_downloader.core.manifest import is_valid_manifest_data
from csf_downloader.core.utils import read_json, write_json
from csf_downloader.services.providers.base import ManifestProvider

logger = logging.getLogger(__name__)

# Timeout (seconds) for every external HTTP request.
HTTP_TIMEOUT: int = 20


class ManifestHubManifestProvider(ManifestProvider):
    """
    Steam manifest provider using ManifestHub.
    Focuses on depot-specific manifest retrieval and metadata extraction.
    Attributes:
        api_key: ManifestHub API key.
        needs_depots: Always True for this provider.
    """

    def __init__(self, download_path: str | Path | None, api_key: str | None = None) -> None:
        super().__init__(download_path, provider_id="manifesthub")
        self.api_key = api_key
        self.needs_depots = True

    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Download a single depot manifest by depotid and manifestid.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Must include 'depotid' and 'manifestid'.
        Returns:
            List containing the downloaded filename.
        """
        depotid = kwargs.get("depotid") or kwargs.get("depot_id")
        manifestid = kwargs.get("manifestid") or kwargs.get("manifest_id")

        if not self.api_key or not depotid or not manifestid:
            logger.debug(f"ManifestHub requested for App ID {app_id} but missing API key, DepotID, or ManifestID")
            return []

        # Extract relevant keys/tokens for this appid/depot
        await self._extract_relevant_metadata(app_id, depotid, manifest_build_dir)

        url = (
            f"https://api.manifesthub1.filegear-sg.me/manifest"
            f"?apikey={self.api_key}&depotid={depotid}&manifestid={manifestid}"
        )

        async with aiohttp.ClientSession() as session:
            for attempt in range(3):
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)) as response:
                        if response.status != 200:
                            logger.warning(
                                f"ManifestHub returned status {response.status} for "
                                f"Depot {depotid}, Manifest {manifestid}"
                            )
                            return []

                        content = await response.read()
                        if not is_valid_manifest_data(content):
                            logger.warning(
                                f"ManifestHub returned invalid manifest payload for "
                                f"Depot {depotid}, Manifest {manifestid}"
                            )
                            return []

                        filename = f"{depotid}_{manifestid}.manifest"
                        manifest_path = Path(manifest_build_dir) / filename

                        manifest_path.write_bytes(content)

                        return [filename]
                except Exception as e:
                    logger.error(f"Failed to fetch manifest from ManifestHub (attempt {attempt + 1}/3): {e}")
                    if attempt < 2:
                        await asyncio.sleep(2**attempt)

            return []

    async def _extract_relevant_metadata(self, app_id: str | int, depotid: Any, manifest_build_dir: str | Path) -> None:
        """Extract needed keys/tokens from the global DB."""
        manifest_build_dir = Path(manifest_build_dir)
        manifest_build_dir.mkdir(parents=True, exist_ok=True)
        source_dir = Path(__file__).resolve().parent

        # Handle app access token
        token_file = manifest_build_dir / "token.json"

        if not token_file.exists():
            try:
                raw = read_json(source_dir / "appaccesstokens.json")
                global_tokens = raw or {}
                if str(app_id) in global_tokens:
                    write_json(
                        token_file,
                        {str(app_id): global_tokens[str(app_id)]},
                    )
            except Exception as e:
                logger.debug(f"Failed to extract App Access Token for {app_id}: {e}")

        # Handle depot key
        keys_file = manifest_build_dir / "keys.json"
        try:
            current_keys = read_json(keys_file) or {}
            if str(depotid) not in current_keys:
                raw_keys = read_json(source_dir / "depotkeys.json")
                global_keys = raw_keys or {}
                if str(depotid) in global_keys:
                    current_keys[str(depotid)] = global_keys[str(depotid)]
                    write_json(keys_file, current_keys)
        except Exception as e:
            logger.debug(f"Failed to extract Depot Key for {depotid}: {e}")
