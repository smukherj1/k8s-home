"""Fixtures for the helm-updater end-to-end tests.

The script is run the way an operator runs it — ``python scripts/update-helm-versions.py``
in a subprocess against a throwaway manifests directory — so the tests cover the real CLI,
real YAML round-tripping and real file writes. The only mock is the external dependency:
a fake ``requests`` package on PYTHONPATH (see ``tests/fakes/requests``) replays canned
HTTP responses, and any request that is not covered by the canned rules fails the test.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "update-helm-versions.py"
FAKES_DIR = Path(__file__).resolve().parent / "fakes"


class Result:
    """Outcome of one script invocation."""

    def __init__(self, proc, calls):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.calls = calls

    @property
    def urls(self):
        return [c["url"] for c in self.calls]

    @property
    def output(self):
        return self.stdout + self.stderr

    def calls_to(self, needle):
        return [c for c in self.calls if needle in c["url"]]


@pytest.fixture
def manifests(tmp_path):
    """A throwaway manifests directory the script can upgrade in place."""
    d = tmp_path / "applications"
    d.mkdir()
    return d


@pytest.fixture
def run_script(tmp_path, manifests):
    """Runs the real script; ``rules`` is the canned HTTP response list."""

    def _run(*args, rules=(), env=None, cwd=None):
        rules_path = tmp_path / "http-rules.json"
        rules_path.write_text(json.dumps(list(rules)))
        calls_path = tmp_path / "http-calls.json"

        child_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("PYTHONPATH", "GITHUB_BASIC_AUTH", "FAKE_HTTP_RULES", "FAKE_HTTP_CALLS")
        }
        child_env["PYTHONPATH"] = str(FAKES_DIR)
        child_env["FAKE_HTTP_RULES"] = str(rules_path)
        child_env["FAKE_HTTP_CALLS"] = str(calls_path)
        child_env.update(env or {})

        cli_args = list(args) if args else ["--dir", str(manifests)]
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *cli_args],
            capture_output=True,
            text=True,
            env=child_env,
            cwd=str(cwd or tmp_path),
            timeout=120,
        )

        calls = json.loads(calls_path.read_text()) if calls_path.exists() else []
        result = Result(proc, calls)

        assert "Traceback" not in result.stderr, f"script crashed:\n{result.output}"
        assert result.returncode == 0, f"script exited {result.returncode}:\n{result.output}"
        unmatched = [c["url"] for c in calls if c.get("unmatched")]
        assert not unmatched, f"unmocked HTTP request(s): {unmatched}"
        return result

    return _run


@pytest.fixture
def write_manifest(manifests):
    def _write(name, text):
        path = manifests / name
        path.write_text(text)
        return path

    return _write


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """The test process itself must never reach out either."""

    def _blocked(*args, **kwargs):
        raise AssertionError(f"test attempted a real network call: {args!r}")

    import socket

    monkeypatch.setattr(socket.socket, "connect", _blocked)
