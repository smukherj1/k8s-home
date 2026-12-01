"""End-to-end tests for scripts/update-helm-versions.py.

Each test runs the whole script — argument parsing, manifest discovery, version lookup, YAML
round-trip and file writes — against a throwaway manifests directory, and asserts on the
observable outcome: what got written to disk, what the script reported and which HTTP requests
it made. The only mocked dependency is the network, injected as the script's HTTP session.
Individual helpers in scripts/lib/helm.py are deliberately not unit-tested; they are covered
through the paths below.
"""

import re

from helm_manifests import http_app, index_yaml, oci_app

PIHOLE_REPO = "https://mojo2600.github.io/pihole-kubernetes"
JELLYFIN_REPO = "https://jellyfin.github.io/jellyfin-helm"
IMMICH_REPO = "oci://ghcr.io/immich-app/immich-charts/immich"
IMMICH_TAGS_URL = "ghcr.io/v2/immich-app/immich-charts/immich/tags/list"


def revision_of(text, chart):
    """Returns the targetRevision that sits next to ``chart`` in a manifest."""
    match = re.search(rf"chart: {chart}\n\s+repoURL: \S+\n\s+targetRevision: (\S+)", text)
    assert match, f"chart {chart} not found in manifest"
    return match.group(1)


# --------------------------------------------------------------------------------------
# HTTP(S) Helm repositories
# --------------------------------------------------------------------------------------


def test_http_chart_upgrade_bumps_only_the_helm_source(manifests, write_manifest, run_script):
    """A newer stable release is applied; the git ref source and the rest of the file survive."""
    write_manifest(
        "pihole.yml",
        "# managed by argocd\n"
        + http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"),
    )
    result = run_script(
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["3.0.0-rc.4", "3.0.0-rc.3", "2.39.0", "2.38.0"]),
            }
        ]
    )

    assert "Update pihole from 2.38.0 to 2.39.0" in result.stdout
    assert result.urls == [f"{PIHOLE_REPO}/index.yaml"]

    text = (manifests / "pihole.yml").read_text()
    assert revision_of(text, "pihole") == "2.39.0"
    # the values ref source keeps tracking main — only the chart version was touched
    assert "targetRevision: main" in text
    assert "https://github.com/smukherj1/k8s-home.git" in text
    assert "$values/applications/pihole/helm/values.yml" in text
    # leading comment preserved by the ruamel round-trip
    assert text.startswith("# managed by argocd")


def test_http_chart_already_current_leaves_file_untouched(manifests, write_manifest, run_script):
    path = write_manifest("jellyfin.yml", http_app("jellyfin", "jellyfin", JELLYFIN_REPO, "3.7.0"))
    before = path.read_bytes()

    result = run_script(
        rules=[
            {
                "url_contains": f"{JELLYFIN_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("jellyfin", ["3.8.0-rc.1", "3.7.0", "3.6.0"]),
            }
        ]
    )

    assert "All charts are up to date." in result.stdout
    assert "Update" not in result.stdout
    assert path.read_bytes() == before


def test_prereleases_are_never_offered_as_the_upgrade(manifests, write_manifest, run_script):
    """The pihole regression: index.yaml lists an rc above the newest stable release."""
    write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    run_script(
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                # exactly the shape Helm serves for mojo2600.github.io/pihole-kubernetes
                "status": 200,
                "text": index_yaml(
                    "pihole", ["3.0.0-rc.4", "3.0.0-rc.3", "3.0.0-beta.1", "2.39.0", "2.38.0"]
                ),
            }
        ]
    )

    text = (manifests / "pihole.yml").read_text()
    assert revision_of(text, "pihole") == "2.39.0"
    assert "3.0.0-rc" not in text


def test_chart_with_only_prereleases_is_reported_and_skipped(
    manifests, write_manifest, run_script
):
    path = write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    before = path.read_bytes()

    result = run_script(
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["3.0.0-rc.4", "3.0.0-rc.3"]),
            }
        ]
    )

    assert "no stable versions found" in result.stderr
    assert "All charts are up to date." in result.stdout
    assert path.read_bytes() == before


def test_unparseable_version_entries_are_ignored(manifests, write_manifest, run_script):
    write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    run_script(
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["not-a-version", "2.39.0", "2.38.0"]),
            }
        ]
    )

    assert revision_of((manifests / "pihole.yml").read_text(), "pihole") == "2.39.0"


def test_missing_chart_in_index_is_reported(manifests, write_manifest, run_script):
    path = write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    before = path.read_bytes()

    result = run_script(
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("some-other-chart", ["9.9.9"]),
            }
        ]
    )

    assert "chart 'pihole' not found in repo" in result.stderr
    assert path.read_bytes() == before


def test_index_fetch_failure_does_not_block_other_charts(
    manifests, write_manifest, run_script
):
    broken = write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    broken_before = broken.read_bytes()
    write_manifest("jellyfin.yml", http_app("jellyfin", "jellyfin", JELLYFIN_REPO, "3.7.0"))

    result = run_script(
        rules=[
            {"url_contains": f"{PIHOLE_REPO}/index.yaml", "status": 500, "text": "boom"},
            {
                "url_contains": f"{JELLYFIN_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("jellyfin", ["3.7.1", "3.7.0"]),
            },
        ]
    )

    assert "failed to fetch index.yaml" in result.stderr
    assert broken.read_bytes() == broken_before
    assert revision_of((manifests / "jellyfin.yml").read_text(), "jellyfin") == "3.7.1"


# --------------------------------------------------------------------------------------
# OCI registries
# --------------------------------------------------------------------------------------


def test_oci_chart_upgrade_mints_anonymous_token(manifests, write_manifest, run_script):
    """No credentials configured: 401 -> /token -> tags/list, and prereleases still skipped."""
    write_manifest("immich.yml", oci_app("immich", "immich", IMMICH_REPO, "0.13.4"))
    result = run_script(
        rules=[
            {"url_contains": IMMICH_TAGS_URL, "status": 401, "times": 1},
            {
                "url_contains": "https://ghcr.io/token",
                "status": 200,
                "json": {"token": "anon-token"},
                "params_contain": {
                    "scope": "repository:immich-app/immich-charts/immich:pull",
                    "service": "ghcr.io",
                },
            },
            {
                "url_contains": IMMICH_TAGS_URL,
                "status": 200,
                "json": {"tags": ["0.14.0-rc.1", "0.13.5", "0.13.4", "latest"]},
            },
        ]
    )

    tags_calls = result.calls_to(IMMICH_TAGS_URL)
    assert len(tags_calls) == 2
    assert "Authorization" not in tags_calls[0]["headers"]
    assert tags_calls[1]["headers"]["Authorization"] == "Bearer anon-token"
    assert len(result.calls_to("https://ghcr.io/token")) == 1

    text = (manifests / "immich.yml").read_text()
    assert revision_of(text, "immich") == "0.13.5"
    assert "0.14.0-rc" not in text


def test_oci_chart_uses_configured_bearer_token(manifests, write_manifest, run_script):
    write_manifest("immich.yml", oci_app("immich", "immich", IMMICH_REPO, "0.13.4"))
    result = run_script(
        rules=[
            {
                "url_contains": IMMICH_TAGS_URL,
                "status": 200,
                "headers_contain": {"Authorization": "Bearer gh-credential"},
                "json": {"tags": ["0.13.5", "0.13.4"]},
            }
        ],
        env={"GITHUB_BASIC_AUTH": "gh-credential"},
    )

    assert result.calls_to("https://ghcr.io/token") == []
    assert revision_of((manifests / "immich.yml").read_text(), "immich") == "0.13.5"


def test_oci_chart_rejected_credentials_fall_back_to_anonymous(
    manifests, write_manifest, run_script
):
    """A stale/limited credential must degrade to the anonymous token, not crash (immich was
    silently skipped for a whole release cycle before this fix)."""
    write_manifest("immich.yml", oci_app("immich", "immich", IMMICH_REPO, "0.13.4"))
    result = run_script(
        rules=[
            {
                "url_contains": IMMICH_TAGS_URL,
                "status": 403,
                "times": 1,
                "headers_contain": {"Authorization": "Bearer bogus"},
            },
            {"url_contains": "https://ghcr.io/token", "status": 200, "json": {"token": "anon"}},
            {"url_contains": IMMICH_TAGS_URL, "status": 200, "json": {"tags": ["0.13.5"]}},
        ],
        env={"GITHUB_BASIC_AUTH": "bogus"},
    )

    assert len(result.calls_to("https://ghcr.io/token")) == 1
    assert revision_of((manifests / "immich.yml").read_text(), "immich") == "0.13.5"


def test_oci_repo_not_found_is_reported(manifests, write_manifest, run_script):
    path = write_manifest("immich.yml", oci_app("immich", "immich", IMMICH_REPO, "0.13.4"))
    before = path.read_bytes()

    result = run_script(rules=[{"url_contains": IMMICH_TAGS_URL, "status": 404}])

    assert "OCI repo not found" in result.stderr
    assert path.read_bytes() == before


# --------------------------------------------------------------------------------------
# Manifest shapes and collection
# --------------------------------------------------------------------------------------


def test_single_source_and_multi_source_applications_both_upgrade(
    manifests, write_manifest, run_script
):
    write_manifest(
        "jellyfin.yml",
        http_app("jellyfin", "jellyfin", JELLYFIN_REPO, "3.7.0", multi_source=False),
    )
    write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    run_script(
        rules=[
            {
                "url_contains": f"{JELLYFIN_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("jellyfin", ["3.7.1"]),
            },
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["2.39.0"]),
            },
        ]
    )

    assert revision_of((manifests / "jellyfin.yml").read_text(), "jellyfin") == "3.7.1"
    assert revision_of((manifests / "pihole.yml").read_text(), "pihole") == "2.39.0"


def test_non_application_and_non_helm_manifests_are_ignored(manifests, write_manifest, run_cli):
    write_manifest(
        "deployment.yml",
        "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n"
        "spec:\n  replicas: 1\n",
    )
    write_manifest(
        "external.yml",
        "apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: ext\n"
        "spec:\n  project: default\n  source:\n"
        "    repoURL: https://github.com/smukherj1/k8s-home.git\n"
        "    path: applications/ext\n    targetRevision: main\n",
    )
    write_manifest("notes.txt", "not a manifest at all\n")

    proc = run_cli("--dir", str(manifests))

    assert proc.returncode == 0
    assert "No Helm charts found to update." in proc.stdout
    assert (manifests / "deployment.yml").read_text().endswith("replicas: 1\n")


def test_unparseable_manifest_warns_and_others_still_upgrade(
    manifests, write_manifest, run_script
):
    write_manifest("broken.yml", "kind: Application\nspec: [oops\n")
    write_manifest("jellyfin.yml", http_app("jellyfin", "jellyfin", JELLYFIN_REPO, "3.7.0"))

    result = run_script(
        rules=[
            {
                "url_contains": f"{JELLYFIN_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("jellyfin", ["3.7.1"]),
            }
        ]
    )

    assert "Failed to parse broken.yml" in result.stderr
    assert revision_of((manifests / "jellyfin.yml").read_text(), "jellyfin") == "3.7.1"
    assert (manifests / "broken.yml").read_text() == "kind: Application\nspec: [oops\n"


def test_chart_shared_by_two_manifests_is_fetched_once(manifests, write_manifest, run_script):
    write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    write_manifest("pihole-alias.yml", http_app("pihole-alias", "pihole", PIHOLE_REPO, "2.38.0"))

    result = run_script(
        rules=[
            {
                # times=1: a second fetch would hit the fake as an unmocked request
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["2.39.0"]),
                "times": 1,
            }
        ]
    )

    assert len(result.calls_to("index.yaml")) == 1
    assert revision_of((manifests / "pihole.yml").read_text(), "pihole") == "2.39.0"
    assert revision_of((manifests / "pihole-alias.yml").read_text(), "pihole") == "2.39.0"


def test_missing_directory_reports_error(tmp_path, run_cli):
    proc = run_cli("--dir", str(tmp_path / "does-not-exist"))

    assert proc.returncode == 0
    assert "does not exist" in proc.stderr
    assert "No Helm charts found to update." in proc.stdout


def test_cli_exposes_its_options(run_cli):
    proc = run_cli("--help")

    assert proc.returncode == 0
    assert "--dry-run" in proc.stdout
    assert "--dir" in proc.stdout


# --------------------------------------------------------------------------------------
# CLI behaviour
# --------------------------------------------------------------------------------------


def test_dry_run_reports_updates_without_writing(tmp_path, manifests, write_manifest, run_script):
    path = write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))
    before = path.read_bytes()

    result = run_script(
        "--dry-run",
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["2.39.0"]),
            }
        ],
    )

    assert "Update pihole from 2.38.0 to 2.39.0" in result.stdout
    assert "Dry run completed. No files were modified." in result.stdout
    assert path.read_bytes() == before


def test_default_directory_is_applications_relative_to_cwd(
    tmp_path, manifests, write_manifest, run_script
):
    write_manifest("pihole.yml", http_app("pihole", "pihole", PIHOLE_REPO, "2.38.0"))

    run_script(
        cwd=tmp_path,
        rules=[
            {
                "url_contains": f"{PIHOLE_REPO}/index.yaml",
                "status": 200,
                "text": index_yaml("pihole", ["2.39.0"]),
            }
        ],
    )

    assert revision_of((manifests / "pihole.yml").read_text(), "pihole") == "2.39.0"
