"""A canned HTTP transport for the helm-updater tests.

``HelmRegistry`` takes its HTTP transport as a constructor argument, so the tests hand it this
object instead of a ``requests.Session``. It offers the slice of the Session API the updater
uses — ``get(url, timeout=..., params=..., headers=...)`` — replays canned responses and
records every call. No import-path tricks, no patching of the ``requests`` module: the real
version-selection logic runs against fake HTTP.

A rule looks like:
    {"url_contains": "ghcr.io/v2/foo/tags/list", "status": 200, "json": {"tags": [...]}}
    {"url_contains": "https://example.com/index.yaml", "status": 200, "text": "..."}
Optional keys:
    "times": N               -> rule may only be consumed N times (default: unlimited)
    "params_contain": {...}  -> extra subset match on the request params
    "headers_contain": {...} -> extra subset match on the request headers

Any request no rule matches is recorded as unmatched and answered with 599; the test harness
fails the test on that, so a missing rule can never pass silently.
"""

import json


class FakeResponse:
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


class FakeSession:
    def __init__(self, rules=()):
        self.calls = []
        self._rules = [dict(rule) for rule in rules]
        for rule in self._rules:
            rule["_remaining"] = rule.get("times")

    @property
    def unmatched(self):
        return [c["url"] for c in self.calls if c.get("unmatched")]

    def calls_to(self, needle):
        return [c for c in self.calls if needle in c["url"]]

    def get(self, url, timeout=None, params=None, headers=None, **kwargs):
        record = {
            "url": url,
            "timeout": timeout,
            "params": dict(params or {}),
            "headers": dict(headers or {}),
        }
        for rule in self._rules:
            if rule["_remaining"] == 0:
                continue
            if not self._matches(rule, url, params, headers):
                continue
            if rule["_remaining"] is not None:
                rule["_remaining"] -= 1
            record["matched"] = True
            self.calls.append(record)
            if "json" in rule:
                return FakeResponse(rule.get("status", 200), json.dumps(rule["json"]))
            return FakeResponse(rule.get("status", 200), rule.get("text", ""))

        record["unmatched"] = True
        self.calls.append(record)
        return FakeResponse(599, f"unmatched request: {url}")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    @staticmethod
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
