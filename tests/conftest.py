"""Fixtures for the helm-updater end-to-end tests.

Each test runs the whole script — argparse, manifest collection, version lookup, YAML
round-trip, file writes — against a throwaway manifests directory. The only mocked dependency
is the network: ``main(session=...)`` accepts the HTTP transport, and the tests pass a
``FakeSession`` that replays canned responses.

A few tests run the script as a real subprocess instead, for the paths that need no HTTP at
all, so the CLI entry point and its exit codes are covered too.

Only ``test_*.py`` holds tests (enforced by ``python_files`` in pyproject.toml); this file,
``fake_http.py`` and ``helm_manifests.py`` are support code that the tests import.
"""

import subprocess
import sys

import pytest

import update_helm_versions


class Result:
    """Outcome of one script invocation."""

    def __init__(self, stdout, stderr, calls):
        self.stdout = stdout
        self.stderr = stderr
        self.calls = calls

    @property
    def urls(self):
        return [c["url"] for c in self.calls]

    def calls_to(self, needle):
        return [c for c in self.calls if needle in c["url"]]


@pytest.fixture(scope="session")
def script_path(pytestconfig):
    """Location of the script under test, derived from pytest's rootdir.

    ``pytestconfig.rootpath`` comes from pytest's own config discovery (the directory holding
    pyproject.toml), so no assumption is made about where this test file lives.
    """
    return pytestconfig.rootpath / "scripts" / "update_helm_versions.py"


@pytest.fixture
def manifests(tmp_path):
    """A throwaway manifests directory the script can upgrade in place."""
    d = tmp_path / "applications"
    d.mkdir()
    return d


@pytest.fixture
def run_script(tmp_path, manifests, capsys, monkeypatch):
    """Runs the script in-process; ``rules`` is the canned HTTP response list.

    The working directory is switched to the test's temp dir, so a run with no ``--dir``
    resolves the default ``applications/`` there instead of the repo's real manifests.
    """

    def _run(*cli_args, rules=(), env=None, cwd=None):
        from fake_http import FakeSession

        monkeypatch.delenv("GITHUB_BASIC_AUTH", raising=False)
        for key, value in (env or {}).items():
            monkeypatch.setenv(key, value)
        monkeypatch.chdir(cwd or tmp_path)

        session = FakeSession(rules)
        update_helm_versions.main(list(cli_args), session=session)

        out, err = capsys.readouterr()
        assert "Traceback" not in err, f"script crashed:\n{out}{err}"
        assert not session.unmatched, f"unmocked HTTP request(s): {session.unmatched}"
        return Result(out, err, session.calls)

    return _run


@pytest.fixture
def run_cli(script_path):
    """Runs the script as a real subprocess, for paths that make no HTTP calls."""

    def _run(*args, cwd=None):
        proc = subprocess.run(
            [sys.executable, str(script_path), *args],
            capture_output=True,
            text=True,
            cwd=str(cwd) if cwd else None,
            timeout=120,
        )
        assert "Traceback" not in proc.stderr, f"script crashed:\n{proc.stdout}{proc.stderr}"
        return proc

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
    """Nothing in the test process may reach the network, so a missing seam fails loudly."""

    def _blocked(*args, **kwargs):
        raise AssertionError(f"test attempted a real network call: {args!r}")

    import socket

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
