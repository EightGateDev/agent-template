#!/usr/bin/env python3
"""
Garmin Connect data client via `garth` (resumes the saved session).

Uses garth.connectapi() against Garmin's internal Connect endpoints. Those
endpoints/response shapes are not officially documented and can change — every
getter is defensive (returns {}/[] on failure) so a missing metric never crashes
a briefing.
"""
import sys
from datetime import date, datetime
from pathlib import Path

TOKENS_DIR = Path.home() / ".config" / "garmin"


class NotAuthenticatedError(RuntimeError):
    pass


def _garth():
    try:
        import garth
    except ImportError:
        raise NotAuthenticatedError("garth not installed — run: pip install garth")
    return garth


class GarminClient:
    def __init__(self):
        self.garth = _garth()
        if not TOKENS_DIR.exists() or not any(TOKENS_DIR.glob("*oauth*")):
            raise NotAuthenticatedError("Garmin not connected. Run: garmin_auth.py login <email>")
        try:
            self.garth.resume(str(TOKENS_DIR))
        except Exception as e:
            raise NotAuthenticatedError(f"Garmin session invalid: {e}")
        self.last_error: str | None = None
        self._display_name: str | None = None

    @property
    def _user(self) -> str:
        # usersummary-service wants the profile displayName (a UUID for many
        # accounts); garth's client.username is a different login name and
        # gets 403 there. Sleep accepts either, so fall back to username.
        if self._display_name is None:
            prof = self._api("/userprofile-service/socialProfile") or {}
            self._display_name = prof.get("displayName") or self.garth.client.username
        return self._display_name

    def _api(self, path: str):
        """None on failure; the failure itself is kept in last_error so a
        briefing can say "Garmin error" instead of "no data"."""
        try:
            return self.garth.connectapi(path)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:160]}"
            return None

    def daily_summary(self, day: date | None = None) -> dict:
        d = (day or date.today()).isoformat()
        return self._api(
            f"/usersummary-service/usersummary/daily/{self._user}?calendarDate={d}"
        ) or {}

    def sleep(self, day: date | None = None) -> dict:
        d = (day or date.today()).isoformat()
        return self._api(
            f"/wellness-service/wellness/dailySleepData/{self._user}?date={d}&nonSleepBufferMinutes=60"
        ) or {}

    def hrv(self, day: date | None = None) -> dict:
        d = (day or date.today()).isoformat()
        return self._api(f"/hrv-service/hrv/{d}") or {}

    def stress(self, day: date | None = None) -> dict:
        d = (day or date.today()).isoformat()
        return self._api(f"/wellness-service/wellness/dailyStress/{d}") or {}

    def last_sync(self) -> datetime | None:
        """When the watch last uploaded to Garmin Connect (local time)."""
        r = self._api("/device-service/deviceservice/mylastused") or {}
        ms = r.get("lastUsedDeviceUploadTime") if isinstance(r, dict) else None
        try:
            return datetime.fromtimestamp(int(ms) / 1000) if ms else None
        except (TypeError, ValueError, OSError):
            return None

    def workouts(self, limit: int = 5) -> list:
        return self._api(f"/activitylist-service/activities/search/activities?limit={limit}&start=0") or []
