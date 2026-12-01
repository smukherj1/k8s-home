"""Resolve the newest stable version of a Helm chart from an HTTP or OCI repository."""

import os

import requests
import yaml
from packaging.version import InvalidVersion, Version


def is_oci(url: str) -> bool:
    return url.startswith("oci://")


def latest_stable(versions: list[tuple[str, str]]) -> str:
    """Picks the highest stable version from (raw, compare_key) pairs.

    Pre-releases, release candidates and dev builds are skipped: an rc must never be
    preferred over the newest stable release, and Helm repositories do not order
    `index.yaml` entries by SemVer (an rc can sit at the top of the list).
    """
    stable = []
    for raw, key in versions:
        try:
            parsed = Version(key.lstrip("v"))
        except InvalidVersion:
            continue
        if parsed.is_prerelease or parsed.is_devrelease:
            continue
        stable.append((parsed, raw))

    if not stable:
        raise RuntimeError("no stable versions found")

    stable.sort(reverse=True)
    return stable[0][1]


class HelmRegistry:
    """Looks up chart versions over the network.

    The HTTP transport is a constructor member, so callers can supply any object that offers
    ``requests.Session``'s ``get(url, timeout=..., params=..., headers=...)``. Tests use that
    seam to replay canned responses instead of reaching the network.
    """

    def __init__(self, session: requests.Session | None = None):
        self.session = session if session is not None else requests.Session()

    def latest_version(self, repo_url: str, chart: str) -> str:
        """Fetches the latest version for a given Helm chart and repo URL."""
        if is_oci(repo_url):
            return self._latest_from_oci_repo(repo_url, chart)
        return self._latest_from_http_repo(repo_url, chart)

    def _latest_from_http_repo(self, repo_url: str, chart: str) -> str:
        index_url = repo_url.rstrip("/") + "/index.yaml"

        r = self.session.get(index_url, timeout=10)
        if r.status_code != 200:
            raise RuntimeError(f"failed to fetch index.yaml from {index_url}")

        index = yaml.safe_load(r.text)
        entries = index.get("entries", {})

        if chart not in entries:
            raise RuntimeError(f"chart '{chart}' not found in repo")

        versions = entries[chart]
        if not versions:
            raise RuntimeError(f"no versions found for chart '{chart}'")

        return latest_stable([(entry["version"], str(entry["version"])) for entry in versions])

    def _pull_token(self, registry: str, repo: str) -> str:
        """Mints an anonymous pull token for a registry (ghcr.io, public.ecr.aws, ...).

        The Docker Distribution API rejects unauthenticated /v2/<repo>/tags/list requests with
        401, so a token from the registry token endpoint is required even for public charts.
        """
        r = self.session.get(
            f"https://{registry}/token",
            params={"scope": f"repository:{repo}:pull", "service": registry},
            timeout=10,
        )
        if r.status_code != 200:
            raise RuntimeError(f"failed to obtain a pull token from {registry} ({r.status_code})")

        body = r.json()
        token = body.get("token") or body.get("access_token")
        if not token:
            raise RuntimeError(f"no token returned by {registry}")
        return token

    def _fetch_tags(self, registry: str, repo: str) -> list[str]:
        tags_url = f"https://{registry}/v2/{repo}/tags/list"
        # GITHUB_BASIC_AUTH is optional: when set its value is used as a bearer token (useful for
        # private repositories), otherwise an anonymous pull token is minted.
        token = os.getenv("GITHUB_BASIC_AUTH") or None

        for attempt in range(2):
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            r = self.session.get(tags_url, timeout=10, headers=headers)
            if r.status_code in (401, 403) and attempt == 0:
                token = self._pull_token(registry, repo)
                continue
            if r.status_code == 404:
                raise RuntimeError(f"OCI repo not found: {repo}")
            if r.status_code != 200:
                raise RuntimeError(f"failed to fetch tags from {tags_url} ({r.status_code}): {r.text}")
            return r.json().get("tags") or []

        raise RuntimeError(f"unauthorized: could not obtain a pull token for {registry}/{repo}")

    def _latest_from_oci_repo(self, oci_url: str, chart: str) -> str:
        ref = oci_url.removeprefix("oci://").rstrip("/")
        parts = ref.split("/", 1)

        if len(parts) != 2:
            raise RuntimeError("invalid OCI repo URL")

        registry, repo = parts

        # chart name must match final path element
        if not repo.endswith("/" + chart) and repo != chart:
            repo = repo.rstrip("/") + "/" + chart

        tags = self._fetch_tags(registry, repo)
        if not tags:
            raise RuntimeError("no tags found")

        return latest_stable([(tag, tag) for tag in tags])
