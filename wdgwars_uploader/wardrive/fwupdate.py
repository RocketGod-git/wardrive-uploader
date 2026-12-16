"""WardriveESP firmware updates, from the same place Wardrive Go gets them.

The latest version is ``latest`` in ``version.json`` on rocketgod.dev, and each chip
has one app image (``bins/<chip>/wardrive_bridge.bin``) that goes to the board over
Bluetooth (see ``BoardBridge`` OTA). Nothing here is signed: an image must look like
an ESP app image, and the board checks it again before it boots it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

import requests

from .. import __version__
from .esp_proto import is_older

log = logging.getLogger("wdgwars.fwupdate")

SITES = ("https://rocketgod.dev/WardriveESP", "https://rocketgod.dev/iosESP")
CHECK_EVERY_S = 6 * 3600
RECHECK_ON_LINK_S = 1800     # a board linking asks again once this has passed
UA = f"wardrive-uploader/{__version__}"
_VER = re.compile(r"^\d+(\.\d+){1,3}$")
_CHIP = re.compile(r"^esp32[a-z0-9]*$")


def looks_like_image(b: bytes) -> bool:
    return len(b) > 64 * 1024 and b[0] == 0xE9


class Firmware:
    """The latest WardriveESP version and its images, cached on disk per chip."""

    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self.latest: str | None = None
        self.checked_at = 0.0
        self.error = ""
        self._lock = threading.Lock()

    def due(self, every: float = CHECK_EVERY_S) -> bool:
        return time.time() - self.checked_at > every

    def check(self) -> str | None:
        """Ask the site for the latest version. Only ever moves forward."""
        with self._lock:
            self.checked_at = time.time()
            for site in SITES:
                try:
                    r = requests.get(f"{site}/version.json", params={"t": int(time.time())},
                                     headers={"Cache-Control": "no-cache", "User-Agent": UA}, timeout=10)
                    v = str((r.json() or {}).get("latest") or "").strip() if r.status_code == 200 else ""
                except (requests.RequestException, ValueError) as e:
                    self.error = str(e)[:120]
                    continue
                if _VER.match(v):
                    if self.latest is None or is_older(self.latest, v):
                        if self.latest != v:
                            log.info("WardriveESP firmware: latest is %s", v)
                        self.latest = v
                    self.error = ""
                    return self.latest
            return self.latest

    def image(self, chip: str, version: str) -> bytes:
        """The app image for ``chip`` at ``version``, from the cache or downloaded. Raises on failure."""
        chip = chip.lower()
        if not _CHIP.match(chip) or not _VER.match(version):
            raise ValueError(f"no image for {chip} {version}")
        self.cache.mkdir(parents=True, exist_ok=True)
        path = self.cache / f"{chip}@{version}.bin"
        if path.exists():
            b = path.read_bytes()
            if looks_like_image(b):
                return b
        err = "download failed"
        for site in SITES:
            try:
                r = requests.get(f"{site}/bins/{chip}/wardrive_bridge.bin", params={"v": version},
                                 headers={"User-Agent": UA}, timeout=(15, 30))
            except requests.RequestException as e:
                err = str(e)[:120]
                continue
            if r.status_code != 200 or not looks_like_image(r.content):
                err = f"HTTP {r.status_code}" if r.status_code != 200 else "not a firmware image"
                continue
            part = path.with_suffix(".part")
            part.write_bytes(r.content)
            part.replace(path)
            for old in self.cache.glob(f"{chip}@*.bin"):
                if old != path:
                    try:
                        old.unlink()
                    except OSError:
                        pass
            return r.content
        raise RuntimeError(err)
