"""Authorised HTTP to Google's YouTube APIs, the access token, and quota accounting.

Not a command: the scripts of this skill import it. Standard library only, so a step needs no
library attachment to read the APIs.

The token comes from `ai-integration oauth-token --connection YOUTUBE` at the moment of use and
lives only in this process's memory. It is never printed, logged or written to a file, and no error
message here carries a request header.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib"))

from ytskills.common import Refusal, note  # noqa: E402

DATA_API = "https://www.googleapis.com/youtube/v3/"
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2/reports"
REPORTING_API = "https://youtubereporting.googleapis.com/v1/"

# Data API v3 cost in quota units per call, from
# https://developers.google.com/youtube/v3/determine_quota_cost (updated 2026-12-03, read 2026-12-10).
# The default project quota is 10,000 units a day. The Analytics and Reporting APIs do not draw on it.
UNITS = {"videos": 1, "channels": 1, "playlistItems": 1, "commentThreads": 1}
# Methods with a bucket of their own, counted in calls: search.list has 100 calls a day, 1 per call, and
# draws nothing from the 10,000 units (the API's revision history, June 1, 2026).
OWN_BUCKET = {"search": 100}


class QuotaSpent(Refusal):
    """A quota is spent: `bucket` names a method's own bucket ("search"), None for the 10,000 units."""

    def __init__(self, message: str, *, bucket: str | None, reason: str) -> None:
        super().__init__(message)
        self.bucket, self.reason = bucket, reason


def run_command(argv: list[str]) -> tuple[int, str, str]:
    """The one place a subprocess is started for the token; tests replace it."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise Refusal(f"{argv[0]} is not on PATH: these scripts run inside a Sitis run, "
                      "where the worker provides it") from None
    return proc.returncode, proc.stdout, proc.stderr


def access_token(min_ttl: int = 300) -> str:
    # `--field accessToken` prints the token alone; the verb's JSON carries none since ADR-732 (sitis,
    # 2026-12-16), so that what a run prints never holds a live key. Its errors stay JSON on stdout.
    argv = [os.environ.get("AI_INTEGRATION_BIN", "ai-integration"), "oauth-token",
            "--connection", "YOUTUBE", "--min-ttl", str(min_ttl), "--field", "accessToken"]
    code, out, err = run_command(argv)
    token = out.strip()
    if code == 0 and token and not token.startswith("{"):
        return token
    try:
        doc = json.loads(token.splitlines()[-1]) if token else {}
    except json.JSONDecodeError:
        doc = {}
    error = doc.get("error") or {} if isinstance(doc, dict) else {}
    message = error.get("message") or err.strip()[:300] or f"exit {code}"
    raise Refusal(f"no YouTube token: {message}. 'not given' means the recipe or step does not "
                  "declare YOUTUBE_REFRESH_TOKEN; 'not connected' or 'reconnect' means the owner "
                  "connects YouTube on the project's credentials page")


def http_request(method: str, url: str, headers: dict[str, str],
                 body: bytes | None = None) -> tuple[int, bytes]:
    """The one place the network is touched; tests replace it."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        raise Refusal(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {e.reason}") from None


def _google_error(status: int, payload: bytes) -> tuple[str, str]:
    try:
        err = json.loads(payload).get("error", {})
    except (json.JSONDecodeError, AttributeError):
        return "", payload[:200].decode("utf-8", "replace")
    reasons = [e.get("reason", "") for e in err.get("errors", []) if isinstance(e, dict)]
    return (reasons[0] if reasons else str(err.get("status", ""))), str(err.get("message", ""))


class Client:
    """One run's view of the APIs: a token fetched once and renewed on 401, and the quota spent."""

    def __init__(self) -> None:
        self._token: str | None = None
        self.units = 0
        self.calls: dict[str, int] = {}

    def _auth(self, renew: bool = False) -> dict[str, str]:
        if self._token is None or renew:
            self._token = access_token()
        return {"Authorization": f"Bearer {self._token}"}

    def request(self, method: str, url: str, params: dict[str, Any] | None = None,
                body: Any = None, raw: bool = False) -> Any:
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            url = f"{url}?{urllib.parse.urlencode(clean, doseq=True)}"
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        status, payload = http_request(method, url, {**headers, **self._auth()}, data)
        if status == 401:
            status, payload = http_request(method, url, {**headers, **self._auth(renew=True)}, data)
        if status >= 400:
            reason, message = _google_error(status, payload)
            where = urllib.parse.urlsplit(url).path
            if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
                bucket = next((r for r in OWN_BUCKET if where.endswith("/" + r)), None)
                if bucket:
                    # Its own bucket is spent, not the 10,000 units: say which, so a caller can keep what
                    # the other reads gave (review 6, L).
                    raise QuotaSpent(f"{where}: {reason} — {bucket}.list's own bucket of {OWN_BUCKET[bucket]} "
                                     f"calls a day is spent (the 10,000 units are not; {self.units} spent this "
                                     "run). It resets at midnight Pacific time", bucket=bucket, reason=reason)
                raise QuotaSpent(f"{where}: {reason} — the API quota is spent; spent this run: "
                                 f"{self.units} units. Data API quota resets at midnight Pacific time",
                                 bucket=None, reason=reason)
            if status == 403 and reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
                                            "PERMISSION_DENIED", "forbidden"):
                raise Refusal(f"{where}: HTTP 403 {reason} — the connection lacks the scope this "
                              f"read needs ({message}); the owner reconnects YouTube with it")
            raise Refusal(f"{where}: HTTP {status} {reason} {message}".strip())
        if raw:
            return payload
        try:
            return json.loads(payload) if payload else {}
        except json.JSONDecodeError:
            raise Refusal(f"{urllib.parse.urlsplit(url).path}: the answer is not JSON") from None

    def data_api(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        self._auth()  # no token, no call: nothing is spent and nothing should be counted
        self.calls[resource] = self.calls.get(resource, 0) + 1
        if resource in OWN_BUCKET:
            note(f"[quota] {resource}.list +1 call of its own {OWN_BUCKET[resource]} a day, "
                 f"{self.calls[resource]} this run")
        else:
            units = UNITS.get(resource, 1)
            self.units += units
            note(f"[quota] {resource}.list +{units} unit(s), {self.units} this run")
        return self.request("GET", DATA_API + resource, params)

    def quota(self) -> dict[str, Any]:
        return {"data_api_units": self.units, "search_calls": self.calls.get("search", 0),
                "calls": dict(self.calls),
                "note": "Data API units, of 10,000 a day; search.list is counted apart, in calls of its own "
                        "100 a day. Analytics and Reporting API calls are not counted against either."}


def batches(items: list[str], size: int) -> list[list[str]]:
    return [items[i:i + size] for i in range(0, len(items), size)]
