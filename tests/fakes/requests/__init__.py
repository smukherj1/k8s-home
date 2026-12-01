# Offline stand-in for the `requests` package.
#
# The update script is exercised as a real subprocess, so the only thing mocked is the
# external dependency: this package shadows `requests` on PYTHONPATH and replays canned
# HTTP responses from the JSON rules file named by FAKE_HTTP_RULES. Every call is recorded
# to FAKE_HTTP_CALLS so tests can assert on the request that was actually made.
#
# A rule looks like:
#   {"url_contains": "ghcr.io/v2/foo/tags/list", "status": 200, "json": {"tags": [...]}}
#   {"url_contains": "https://example.com/index.yaml", "status": 200, "text": "..."}
# Optional keys:
#   "times": N              -> rule may only be consumed N times (default: unlimited)
#   "params_contain": {...} -> extra subset match on the request params
#   "headers_contain": {...}-> extra subset match on the request headers
#
# A request that matches no rule gets status 599 and is recorded as "unmatched"; the test
# harness treats any unmatched call as a failure so a broken rule can never pass silently.

import atexit
import json
import os


class _Response:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text
        self.headers = {}

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"{self.status_code} response")

    def __repr__(self):
        return f"<FakeResponse [{self.status_code}]>"


with open(os.environ["FAKE_HTTP_RULES"]) as _f:
    _rules = json.load(_f)
for _rule in _rules:
    _rule["_remaining"] = _rule.get("times")

_calls = []


def _matches(rule, url, params, headers):
    needle = rule.get("url_contains")
    if needle is None:
        return False
    needles = needle if isinstance(needle, list) else [needle]
    if not all(n in url for n in needles):
        return False
    for key, expected in (rule.get("params_contain") or {}).items():
        if (params or {}).get(key) != expected:
            return False
    for key, expected in (rule.get("headers_contain") or {}).items():
        if (headers or {}).get(key) != expected:
            return False
    return True


def get(url, timeout=None, params=None, headers=None, **kwargs):
    record = {
        "url": url,
        "timeout": timeout,
        "params": dict(params or {}),
        "headers": dict(headers or {}),
    }
    for rule in _rules:
        if rule["_remaining"] == 0:
            continue
        if not _matches(rule, url, params, headers):
            continue
        if rule["_remaining"] is not None:
            rule["_remaining"] -= 1
        record["matched"] = True
        _calls.append(record)
        if "json" in rule:
            return _Response(rule.get("status", 200), json.dumps(rule["json"]))
        return _Response(rule.get("status", 200), rule.get("text", ""))

    record["unmatched"] = True
    _calls.append(record)
    return _Response(599, f"unmatched request: {url}")


def post(*args, **kwargs):
    raise RuntimeError("the update script is not expected to POST")


def _dump():
    path = os.environ.get("FAKE_HTTP_CALLS")
    if not path:
        return
    with open(path, "w") as f:
        json.dump(_calls, f, indent=2)


atexit.register(_dump)
