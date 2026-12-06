"""Minimal Nightscout API v1 client."""
from __future__ import annotations

import datetime as dt
import logging
import time
from typing import List, Optional
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)

BATCH_SIZE = 500


class NightscoutError(RuntimeError):
    pass


class NightscoutClient:
    """Talks to Nightscout with an access token (NS_TOKEN).

    The token is traded for a short-lived JWT (about 8 hours), which goes in the Authorization header
    of every request, so the token itself is sent only once per JWT and never appears in request URLs
    or logs. A new JWT is fetched shortly before the old one expires, or if Nightscout rejects it.
    """

    # Fetch a new JWT this long before the current one expires.
    RENEW_SECONDS = 300

    def __init__(self, base_url: str, token: str, verify: bool = True,
                 session: Optional[requests.Session] = None, timeout: float = 120) -> None:
        if not token:
            raise ValueError("a Nightscout access token is required")
        self.base_url = base_url
        self.session = session or requests.Session()
        self.timeout = timeout
        self.verify = verify
        self._token = token
        self._jwt: Optional[str] = None
        self._jwt_expires = 0.0
        self.headers = {"Accept": "application/json", "Content-Type": "application/json"}

    @classmethod
    def from_config(cls, config, timeout: float = 120) -> "NightscoutClient":
        return cls(config.ns_url, config.ns_token, verify=not config.ns_skip_tls_verify, timeout=timeout)

    def _renew_jwt(self) -> None:
        r = self.session.get(self.base_url + "api/v2/authorization/request/" + quote(self._token, safe=""),
                             headers={"Accept": "application/json"}, verify=self.verify, timeout=self.timeout)
        if r.status_code == 401:
            raise NightscoutError("Nightscout rejected NS_TOKEN: check it in Admin Tools -> Subjects")
        if r.status_code >= 300:
            raise NightscoutError("Nightscout token exchange failed (%s): %s" % (r.status_code, r.text[:300]))
        body = r.json()
        self._jwt = body["token"]
        # exp is a Unix time; fall back to an hour if the server leaves it out
        self._jwt_expires = float(body.get("exp") or time.time() + 3600)

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        for attempt in (0, 1):
            if self._jwt is None or time.time() > self._jwt_expires - self.RENEW_SECONDS:
                self._renew_jwt()
            headers = dict(self.headers, Authorization="Bearer " + self._jwt)
            r = self.session.request(method, self.base_url + path, headers=headers, verify=self.verify,
                                     timeout=self.timeout, **kwargs)
            if r.status_code == 401 and attempt == 0:
                self._jwt = None  # expired or revoked early (e.g. Nightscout restarted): get a new one
                continue
            break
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

    # Bulk lookup / removal, used by --wipe. `query` holds Nightscout find[...] parameters.

    def find_entries(self, query: dict) -> List[dict]:
        return self._request("GET", "api/v1/entries.json", params=dict(query, count=10_000_000)).json()

    def find_treatments(self, query: dict) -> List[dict]:
        return self._request("GET", "api/v1/treatments.json", params=dict(query, count=10_000_000)).json()

    def delete_entries(self, query: dict) -> int:
        return self._deleted(self._request("DELETE", "api/v1/entries", params=query))

    def delete_treatments(self, query: dict) -> int:
        return self._deleted(self._request("DELETE", "api/v1/treatments", params=query))

    def delete_treatment(self, created_at: str, event_type: str, entered_by: str) -> int:
        """Delete the treatment(s) we uploaded with exactly this time and event type."""
        return self.delete_treatments({"find[created_at]": created_at, "find[eventType]": event_type,
                                       "find[enteredBy]": entered_by})

    def delete_profile(self, profile_id: str) -> None:
        self._request("DELETE", "api/v1/profile/%s" % profile_id)

    @staticmethod
    def _deleted(r: requests.Response) -> int:
        try:
            body = r.json()
            return int(body.get("deletedCount", body.get("n", -1)))
        except (ValueError, AttributeError, TypeError):
            return -1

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
