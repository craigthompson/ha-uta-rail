"""Keep the schedule in effect, and the next one, across UTA's service changes.

UTA replaces GTFS.zip with its next schedule a couple of weeks before that
schedule starts. Until then the realtime feeds keep using the current
schedule's trip IDs, so switching early would hide every train. Both feeds
are saved to disk so a restart in between does not lose the current one.

Everything here does blocking file I/O and parsing: run it in an executor.
"""

from __future__ import annotations

from datetime import date
import logging
import os
from pathlib import Path

from . import gtfs

_LOGGER = logging.getLogger(__name__)
_CURRENT = "current"
_NEXT = "next"


class Schedules:
    """The saved current and next GTFS feeds, and the parsed one in use."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._info: dict[str, dict] = {}
        self._loaded = False
        self.static: gtfs.Static | None = None
        self.active_version: str | None = None

    def _path(self, slot: str) -> Path:
        return self._directory / f"{slot}.zip"

    def _load(self) -> None:
        self._loaded = True
        for slot in (_CURRENT, _NEXT):
            path = self._path(slot)
            if not path.exists():
                continue
            try:
                self._info[slot] = gtfs.feed_info(path.read_bytes())
            except Exception as err:  # noqa: BLE001 - a bad cache file is replaced by the next download
                _LOGGER.warning("Ignoring the saved UTA schedule %s: %s", path.name, err)
                path.unlink(missing_ok=True)

    def _save(self, slot: str, data: bytes, info: dict) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        temporary = self._path(slot).with_suffix(".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, self._path(slot))
        self._info[slot] = info

    def _drop(self, slot: str) -> None:
        self._path(slot).unlink(missing_ok=True)
        self._info.pop(slot, None)

    def _store(self, data: bytes, today: date) -> tuple[str, gtfs.Static] | None:
        """Save a downloaded feed in the slot it belongs to and return it parsed, if it is new."""
        info = gtfs.feed_info(data)
        if any(saved["version"] == info["version"] for saved in self._info.values()):
            return None
        static = gtfs.parse_static(data)  # check it is usable before replacing a saved feed
        if gtfs.in_effect(info, today) or _CURRENT not in self._info:
            self._save(_CURRENT, data, info)
            upcoming = self._info.get(_NEXT)
            if upcoming and (info["start"] is None or (upcoming["start"] and upcoming["start"] <= info["start"])):
                self._drop(_NEXT)
            # With nothing else saved, a schedule that has not started yet
            # beats no schedule, and it is the one that starts next.
            if not gtfs.in_effect(info, today):
                _LOGGER.info("UTA's only schedule, %s, starts on %s", info["version"], info["start"])
        else:
            _LOGGER.info("Saving UTA's next schedule, %s, which starts on %s", info["version"], info["start"])
            self._save(_NEXT, data, info)
        return info["version"], static

    def update(self, downloaded: bytes | None, today: date) -> bool:
        """Take a downloaded feed, roll over to the next schedule once it starts, and return whether static changed."""
        if not self._loaded:
            self._load()
        new = self._store(downloaded, today) if downloaded is not None else None

        upcoming = self._info.get(_NEXT)
        if upcoming and gtfs.in_effect(upcoming, today):
            _LOGGER.info("UTA's schedule %s is now in effect", upcoming["version"])
            os.replace(self._path(_NEXT), self._path(_CURRENT))
            self._info[_CURRENT] = self._info.pop(_NEXT)

        current = self._info.get(_CURRENT)
        if current is None or current["version"] == self.active_version:
            return False
        if new is not None and new[0] == current["version"]:
            self.static = new[1]
        else:
            self.static = gtfs.parse_static(self._path(_CURRENT).read_bytes())
        self.active_version = current["version"]
        return True

    def remove(self) -> None:
        """Delete the saved feeds."""
        for slot in (_CURRENT, _NEXT):
            self._path(slot).unlink(missing_ok=True)
            self._path(slot).with_suffix(".tmp").unlink(missing_ok=True)
        if self._directory.exists() and not any(self._directory.iterdir()):
            self._directory.rmdir()
