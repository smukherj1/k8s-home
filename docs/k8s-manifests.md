# Application Kubernetes Manifests

The application kubernetes manifests are located in the `applications` directory. The YAML files directly under
this directory are the manifests for the ArgoCD applications.

Under the `applications` directory, there are subdirectories for each application with the same name as the
application manifest (without the .yml extension).

## Updating Helm Chart Versions

To keep the fleet up to date, there is a script to automatically check for and apply updates to Helm chart versions
referenced in the ArgoCD manifests.

### Running Updates

You can run the update script from the root of the repository:

```bash
# Preview changes without applying them
./scripts/update-helm-versions.py --dry-run

# Apply updates to the manifests
./scripts/update-helm-versions.py
```

The script will:
1. Scan all `.yml` files in the `applications/` directory.
2. Identify resources of type `Application` that use Helm charts.
3. Fetch the latest stable version for each chart.
4. Update the `targetRevision` in the YAML files if a newer version is available.

## Technical Documentation: Helm Update Scripts

The update process is powered by two Python scripts. `uv` is used to manage the dependencies of these scripts.

### `scripts/update-helm-versions.py`

This is the main orchestrator script. It handles the I/O, manifest manipulation, and queries the latest version of Helm charts.

- **Manifest Parsing**: It uses `ruamel.yaml` to parse and write YAML files. This preserves
  comments, quotes, and block styles, ensuring that the automated updates don't create "noisy" diffs in Git.
- **Chart Discovery**: It scans both `spec.source` and `spec.sources` in ArgoCD Application manifests,
  supporting both single-source and multi-source configurations.
- **Latest Version Discovery**: It uses the `scripts/lib/helm.py` library to query latest versions.
    - **Repository Support**:
        - **Standard HTTP**: Fetches and parses the `index.yaml` from traditional Helm repositories.
        - **OCI Registry**: Uses the Docker Distribution API v2 (`tags/list` endpoint) to query versions from
          registries like `ghcr.io` or `public.ecr.aws`.
    - **Version Selection**: 
        - It uses the `packaging.version` library to parse tags.
        - It automatically filters out pre-releases, alpha, beta, and release candidates to ensure only stable
          versions are suggested. This applies to both `index.yaml` entries and OCI tags — Helm repositories do not
          order `index.yaml` by SemVer, so the first entry can be a release candidate.
        - Versions are sorted according to SemVer rules to determine the "latest".
    - **Authentication**: OCI registries are queried with an anonymous pull token minted from the registry's token
      endpoint. Setting the optional `GITHUB_BASIC_AUTH` environment variable uses that value as a bearer token
      instead, which is needed for private or rate-limited registries; if it is rejected, the script falls back to
      the anonymous token.

## Testing the Update Script

The suite in `tests/` is end-to-end: each test runs `scripts/update-helm-versions.py` as a subprocess against a
throwaway `applications/` directory and asserts on the observable result (what was written to disk, what the script
printed, which HTTP requests it made). Helper functions in `scripts/lib/helm.py` are not unit-tested directly; they
are covered through the script paths below.

The only mocked dependency is HTTP. `tests/fakes/requests` shadows the `requests` package on `PYTHONPATH` and
replays canned responses from a per-test rules list, so the suite never touches the network — any request that no
canned rule matches fails the test instead of silently succeeding.

```bash
uv sync          # installs pytest (dev dependency group)
uv run pytest
```

Covered variations: HTTP repository upgrades (including an `index.yaml` that lists a release candidate above the
newest stable release), OCI registry upgrades with an anonymous pull token, `GITHUB_BASIC_AUTH` accepted and
rejected, dry runs, already-current charts, charts with only prereleases, a failing chart not blocking the others,
single-source vs multi-source Applications, duplicate charts across manifests, and unparseable manifests.
