import logging
from pathlib import Path

import aiohttp

from csf_downloader.services.providers.base import (
    ZIP_MAGIC,
    ManifestProvider,
    extract_manifest_files,
    fetch_url_with_retry,
)

logger = logging.getLogger(__name__)


class RyuuManifestProvider(ManifestProvider):
    """
    Steam manifest provider using Ryuu's Manifests generator API.
    Retrieves manifests as a bundled ZIP (lua + .manifest binaries) and extracts
    them locally. Authentication is optional: anonymous requests work; an auth key
    is sent via the X-Auth-Key header when configured.

    Note: Ryuu lua files ship with setManifestid lines commented out, so the
    standalone lua is keys-only. We always pull the full zip; manifest IDs arrive
    as {depot}_{manifestid}.manifest binaries alongside the lua.

    Attributes:
        api_key: Optional Ryuu auth key.
        needs_depots: Always False for this provider.
        base_url: Root API endpoint.
    """

    def __init__(self, download_path: str | Path | None, api_key: str | None = None) -> None:
        super().__init__(download_path, provider_id="ryuu")
        self.display_name = "Ryuu"
        self.api_key = api_key
        self.needs_depots = False
        self.base_url = "https://generator.ryuu.lol/api"

    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Pull manifest data from the Ryuu generator API.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Extra arguments.
        Returns:
            List of extracted filenames on success.
        """
        # Endpoint returns a ZIP containing the lua and .manifest binaries
        url = f"{self.base_url}/download/{app_id}"
        headers = {"Accept": "application/zip, application/octet-stream"}
        if self.api_key:
            headers["X-Auth-Key"] = self.api_key

        async with aiohttp.ClientSession() as session:
            result = await fetch_url_with_retry(session, url, headers=headers, provider_name=self.display_name)

        if result is None:
            return []
        status, content = result

        if status == 404:
            logger.debug(f"{self.display_name} has no catalog entry for App ID {app_id}")
            return []
        if status in (401, 403):
            auth_mode = "auth key sent" if self.api_key else "anonymous request"
            logger.warning(
                f"{self.display_name} API rejected request for App ID {app_id} (status {status}, {auth_mode})"
            )
            return []
        if status == 429:
            logger.warning(f"{self.display_name} API rate limit hit for App ID {app_id}; will retry on next harvest")
            return []
        if status != 200:
            logger.warning(f"{self.display_name} API returned status {status} for App ID {app_id}")
            return []
        if not content.startswith(ZIP_MAGIC):
            logger.warning(f"{self.display_name} API returned a non-ZIP response for App ID {app_id}")
            return []

        return extract_manifest_files(content, manifest_build_dir, self.display_name)
