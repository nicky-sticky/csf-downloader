import asyncio
import json
import logging
import stat
from pathlib import Path

import aiofiles
import aiohttp

from csf_downloader.core.manifest import is_valid_manifest_data
from csf_downloader.core.utils import read_json
from csf_downloader.services.providers.base import (
    HTTP_TIMEOUT,
    ManifestProvider,
    extract_manifest_files,
    fetch_url_with_retry,
)

logger = logging.getLogger(__name__)


# Manifest file extensions accepted from the GitHub tree API
TREE_EXTENSIONS = (".manifest", ".vdf")


def _cdn_mirror_urls(repo_name: str, commit_sha: str, path: str) -> list[str]:
    """Build the list of public GitHub content mirror URLs for a file."""
    return [
        f"https://fastly.jsdelivr.net/gh/{repo_name}@{commit_sha}/{path}",
        f"https://ghproxy.org/https://raw.githubusercontent.com/{repo_name}/{commit_sha}/{path}",
        f"https://raw.githubusercontent.com/{repo_name}/{commit_sha}/{path}",
    ]


class GithubManifestProvider(ManifestProvider):
    """
    Fetches Steam manifest files from curated GitHub repositories.
    Tries each configured repo across app-id, build, main, and master branches
    using zipball and tree API strategies.
    Attributes:
        github_token: Optional GitHub Personal Access Token.
        repos: Mapping of repo names to repo types loaded from repos.json.
        needs_depots: Always False for this provider.
    """

    def __init__(self, download_path: str | Path | None, github_token: str | None) -> None:
        super().__init__(download_path, provider_id="github")
        self.display_name = "GitHub"
        self.github_token = github_token

        repos_file = Path(__file__).resolve().parent / "repos.json"
        self.repos = read_json(repos_file) or {}
        self._semaphore = asyncio.Semaphore(15)

    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Try repo and branch combinations until manifests are found.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Extra arguments.
        Returns:
            List of downloaded filenames.
        """
        branches = [str(app_id)]
        if build_id:
            branches.append(f"{app_id}_{build_id}")

        branches.extend(["main", "master"])

        tasks = [
            self._harvest_task(repo_name, repo_type, branch, app_id, manifest_build_dir)
            for repo_name, repo_type in self.repos.items()
            for branch in branches
        ]

        results = await asyncio.gather(*tasks)
        for res in results:
            if res:
                return res

        logger.debug(f"No manifests found on GitHub for App ID {app_id} after searching {len(self.repos)} repos")
        return []

    async def _harvest_task(
        self, repo_name: str, repo_type: str, branch: str, app_id: str | int, manifest_build_dir: str | Path
    ) -> list[str] | None:
        """Internal task wrapper for concurrent harvesting with semaphore control."""
        async with self._semaphore:
            if repo_type == "Branch":
                result = await self._handle_zipball(repo_name, branch, manifest_build_dir)
            else:
                result = await self._harvest_with_retry(repo_name, branch, app_id, manifest_build_dir)

            if result:
                logger.info(
                    f"Successfully harvested {len(result)} manifests for App ID {app_id} "
                    f"from {repo_name} (branch: {branch})"
                )
            return result

    async def _harvest_with_retry(
        self, repo_name: str, branch: str, app_id: str | int, manifest_build_dir: str | Path
    ) -> list[str] | None:
        """Wrapper for tree API strategy to handle transient errors."""
        try:
            return await self._handle_api_tree(repo_name, branch, app_id, manifest_build_dir)
        except Exception as e:
            logger.debug(f"API tree check failed for {repo_name}/{branch}: {e}")
            return None

    async def get_raw_file(self, commit_sha: str, path: str, repo_name: str) -> bytes | None:
        """
        Download a single file from GitHub via CDN mirrors.
        Args:
            commit_sha: Target commit SHA.
            path: Remote path to the file.
            repo_name: GitHub repository name (user/repo).
        Returns:
            Raw file content.
        """
        headers = self._build_headers()

        async with aiohttp.ClientSession() as session:
            for url in _cdn_mirror_urls(repo_name, commit_sha, path):
                try:
                    async with session.get(
                        url, headers=headers, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
                    ) as http_response:
                        if http_response.status == 200:
                            content = await http_response.read()
                            if path.lower().endswith(".manifest") and not is_valid_manifest_data(content):
                                logger.warning(f"Ignoring invalid manifest payload from {url} for {path}")
                                continue
                            return content
                except Exception as e:
                    logger.debug(f"CDN mirror {url} failed: {e}")
                    continue

        return None

    # --- Zipball Strategy ---

    async def _handle_zipball(self, repo_name: str, branch: str, manifest_build_dir: str | Path) -> list[str] | None:
        """Download a branch as a zipball and extract manifest files."""
        url = f"https://api.github.com/repos/{repo_name}/zipball/{branch}"

        async with aiohttp.ClientSession() as session:
            result = await fetch_url_with_retry(
                session, url, headers=self._build_headers(), provider_name=self.display_name
            )
            if result is None or result[0] != 200:
                return None
            zip_data = result[1]

        return extract_manifest_files(zip_data, manifest_build_dir, self.display_name)

    # --- API Tree Strategy ---

    async def _handle_api_tree(
        self, repo_name: str, branch: str, app_id: str | int, manifest_build_dir: str | Path
    ) -> list[str] | None:
        """Walk the GitHub tree API to find and download manifest files."""
        headers = self._build_headers()

        async with aiohttp.ClientSession() as session:
            sha, url = await self._resolve_branch(session, repo_name, branch, headers)
            if not sha or not url:
                return None

            file_paths = await self._list_tree_files(session, url, headers)
            if not file_paths:
                return None

        if branch in ("main", "master"):
            file_paths = self._filter_paths_for_appid(file_paths, app_id)
            if not file_paths:
                return None

        manifest_paths = [p for p in file_paths if p.lower().endswith(TREE_EXTENSIONS)]

        return await self._download_tree_files(manifest_paths, sha, repo_name, manifest_build_dir)

    async def _resolve_branch(
        self, session: aiohttp.ClientSession, repo_name: str, branch: str, headers: dict[str, str]
    ) -> tuple[str | None, str | None]:
        """Fetch branch metadata and return (commit_sha, tree_url)."""
        url = f"https://api.github.com/repos/{repo_name}/branches/{branch}"

        try:
            result = await fetch_url_with_retry(session, url, headers=headers, provider_name=self.display_name)
            if result is None or result[0] != 200:
                return None, None

            info = json.loads(result[1].decode("utf-8"))
            sha = info["commit"]["sha"]
            tree_url = f"{info['commit']['commit']['tree']['url']}?recursive=1"
            return sha, tree_url
        except Exception as e:
            logger.debug(f"Failed to resolve branch {branch} for {repo_name}: {e}")
            return None, None

    async def _list_tree_files(
        self, session: aiohttp.ClientSession, tree_url: str, headers: dict[str, str]
    ) -> list[str]:
        """Fetch the full recursive tree and return a list of blob file paths."""
        try:
            result = await fetch_url_with_retry(session, tree_url, headers=headers, provider_name=self.display_name)
            if result is None or result[0] != 200:
                return []

            data = json.loads(result[1].decode("utf-8"))
            return [item["path"] for item in data.get("tree", []) if item["type"] == "blob"]
        except Exception as e:
            logger.error(f"Failed to list tree files for {tree_url}: {e}")
            return []

    def _filter_paths_for_appid(self, file_paths: list[str], app_id: str | int) -> list[str]:
        """Filter tree paths to only those belonging to a specific App ID."""
        return [path for path in file_paths if f"/{app_id}/" in f"/{path}" or Path(path).name.startswith(f"{app_id}_")]

    async def _download_tree_files(
        self, file_paths: list[str], sha: str, repo_name: str, manifest_build_dir: str | Path
    ) -> list[str] | None:
        """Download a list of files from the tree and save them."""
        downloaded = []
        manifest_build_dir = Path(manifest_build_dir)

        for path in file_paths:
            content = await self.get_raw_file(sha, path, repo_name)
            if not content:
                continue

            filename = Path(path).name
            output_path = manifest_build_dir / filename

            async with aiofiles.open(output_path, "wb") as f:
                await f.write(content)

            output_path.chmod(stat.S_IWRITE)
            downloaded.append(filename)

        return downloaded if downloaded else None

    # --- Shared Helpers ---

    def _build_headers(self) -> dict[str, str]:
        """Construct GitHub API request headers."""
        headers = {"Accept": "application/vnd.github.v3+json"}

        if self.github_token:
            if self.github_token.startswith("github_pat_"):
                headers["Authorization"] = f"Bearer {self.github_token}"
            else:
                headers["Authorization"] = f"token {self.github_token}"

        return headers
