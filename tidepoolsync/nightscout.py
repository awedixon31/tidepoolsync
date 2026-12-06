"""Minimal Nightscout API v1 client."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
from typing import List, Optional

import requests

log = logging.getLogger(__name__)

BATCH_SIZE = 500


class NightscoutError(RuntimeError):
    pass


class NightscoutClient:
    def __init__(self, base_url: str, api_secret: Optional[str] = None, token: Optional[str] = None,
                 verify: bool = True, session: Optional[requests.Session] = None, timeout: float = 120) -> None:
        self.base_url = base_url
        self.session = session or requests.Session()
        self.timeout = timeout
        self.verify = verify
        self.headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if api_secret:
            self.headers["api-secret"] = hashlib.sha1(api_secret.encode()).hexdigest()
        self.params = {"token": token} if token else {}

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        params = dict(self.params)
        params.update(kwargs.pop("params", {}) or {})
        r = self.session.request(method, self.base_url + path, headers=self.headers, params=params,
                                 verify=self.verify, timeout=self.timeout, **kwargs)
        if r.status_code >= 300:
            raise NightscoutError("Nightscout %s %s failed (%s): %s" % (method, path, r.status_code, r.text[:300]))
        return r

    def status(self) -> dict:
        return self._request("GET", "api/v1/status.json").json()

    def _post_batches(self, path: str, docs: List[dict]) -> None:
        for i in range(0, len(docs), BATCH_SIZE):
            self._request("POST", path, json=docs[i:i + BATCH_SIZE])

    def upload_entries(self, docs: List[dict]) -> None:
        # Nightscout upserts entries on (sysTime, type), so re-uploading is harmless.
        self._post_batches("api/v1/entries", docs)

    def upload_treatments(self, docs: List[dict]) -> None:
        # Nightscout upserts treatments on (created_at, eventType).
        self._post_batches("api/v1/treatments", docs)

    def profiles(self, count: int = 1000) -> List[dict]:
        return self._request("GET", "api/v1/profile", params={"count": count}).json()

    def upload_profile(self, doc: dict) -> None:
        self._request("POST", "api/v1/profile", json=doc)

    def verify_auth(self) -> dict:
        """Return Nightscout's view of our credentials (canRead/canWrite on recent versions)."""
        return self._request("GET", "api/v1/verifyauth").json()

    def latest_upload_time(self, entered_by: str) -> Optional[dt.datetime]:
        """Timestamp of the newest entry or treatment we uploaded, or None."""
        times = []
        entries = self._request("GET", "api/v1/entries.json",
                                params={"count": 1, "find[device]": entered_by,
                                        # explicit date filter: without one Nightscout only searches recent days
                                        "find[date][$gte]": 1}).json()
        if entries and isinstance(entries[0].get("date"), (int, float)):
            times.append(dt.datetime.fromtimestamp(entries[0]["date"] / 1000, dt.timezone.utc))
        treatments = self._request("GET", "api/v1/treatments.json",
                                   params={"count": 1, "find[enteredBy]": entered_by,
                                           "find[created_at][$gte]": "2000-01-01"}).json()
        if treatments and treatments[0].get("created_at"):
            from .convert import parse_time
            try:
                times.append(parse_time(treatments[0]["created_at"]))
            except ValueError:
                pass
        return max(times) if times else None
