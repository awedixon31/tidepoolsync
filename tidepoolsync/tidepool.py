"""Minimal Tidepool API client."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Iterable, List, Optional

import requests

log = logging.getLogger(__name__)

SESSION_HEADER = "x-tidepool-session-token"

# Tidepool data types we know how to translate.
DATA_TYPES = [
    "cbg",
    "smbg",
    "bolus",
    "wizard",
    "food",
    "basal",
    "insulin",
    "deviceEvent",
    "physicalActivity",
    "bloodKetone",
    "pumpSettings",
]


class TidepoolError(RuntimeError):
    pass


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


class TidepoolClient:
    def __init__(self, base_url: str, email: str, password: str, user_id: Optional[str] = None,
                 session: Optional[requests.Session] = None, timeout: float = 120) -> None:
        self.base_url = base_url
        self.email = email
        self.password = password
        self.user_id = user_id
        self.session = session or requests.Session()
        self.timeout = timeout
        self._token: Optional[str] = None

    def login(self) -> None:
        r = self.session.post(self.base_url + "auth/login", auth=(self.email, self.password), timeout=self.timeout)
        if r.status_code != 200:
            raise TidepoolError("Tidepool login failed (%s): %s" % (r.status_code, r.text[:300]))
        token = r.headers.get(SESSION_HEADER)
        if not token:
            raise TidepoolError("Tidepool login response had no session token")
        self._token = token
        if not self.user_id:
            self.user_id = r.json().get("userid")
        log.info("Logged in to Tidepool (user id %s)", self.user_id)

    def _get(self, path: str, params: dict) -> requests.Response:
        if not self._token:
            self.login()
        for attempt in range(2):
            r = self.session.get(self.base_url + path, params=params,
                                 headers={SESSION_HEADER: self._token}, timeout=self.timeout)
            # An expired or revoked session usually gets 401, but Tidepool sometimes answers 403
            # ("user is not authorized to view data") instead. A fresh login fixes both.
            if r.status_code in (401, 403) and attempt == 0:
                log.info("Tidepool rejected the session (%s), logging in again", r.status_code)
                self.login()
                continue
            if r.status_code != 200:
                raise TidepoolError("Tidepool GET %s failed (%s): %s" % (path, r.status_code, r.text[:300]))
            return r
        raise TidepoolError("Tidepool authentication failed")

    def get_data(self, start: dt.datetime, end: dt.datetime, types: Iterable[str] = DATA_TYPES) -> List[dict]:
        """Return all records with start <= time < end for the given types."""
        if not self._token:
            self.login()
        params = {
            "startDate": iso(start),
            "endDate": iso(end),
            "type": ",".join(types),
        }
        r = self._get("data/%s" % self.user_id, params)
        data = r.json()
        if not isinstance(data, list):
            raise TidepoolError("Unexpected Tidepool response: %r" % (data,))
        return data
