import logging
from abc import ABC, abstractmethod
from pathlib import Path

logger = logging.getLogger(__name__)


class ManifestProvider(ABC):
    """
    Base class for Steam manifest data providers.
    Defines the contract for App ID harvesting across different sources.
    Attributes:
        download_path: Local path for downloads.
        provider_id: Unique identifier for the provider.
        needs_depots: Whether the provider needs specific depot IDs.
    """

    def __init__(self, download_path: str | Path | None, provider_id: str | None = None) -> None:
        self.download_path: str | Path | None = download_path
        self.provider_id: str = provider_id or self.__class__.__name__.lower().replace("manifestprovider", "")
        self.needs_depots: bool = False

    @abstractmethod
    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Download manifest data for a given App ID from provider.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Provider-specific options.
        Returns:
            List of downloaded filenames.
        """
        pass
