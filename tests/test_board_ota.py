"""WardriveESP firmware updates over Bluetooth: the bridge sends `stop`, `ota begin <size>`, the image within the
board's window, `ota end` once all of it is acked, and counts the update done when the board links again on the
new version. Errors the board reports are retried, except the ones a retry can't fix."""

import threading
import time
import unittest

from wdgwars_uploader.wardrive import boards as B
from wdgwars_uploader.wardrive.boards import BoardBridge, BoardInfo, _Session, STREAMING

IMG = bytes([0xE9]) + bytes(70 * 1024 - 1)


class FakeLink:
    kind = "BLE"
    framed = False

    def __init__(self, bid="AA:BB:CC:DD:EE:01", name="WardriveESP-0AE2"):
        self.id, self.name = bid, name
        self.ota = object()
        self.sent: list[str] = []
        self.data = bytearray()
        self.closed = False

    def send(self, command: str) -> bool:
        self.sent.append(command)
        return True

    def close(self) -> None:
        self.closed = True

    def ota_chunk(self) -> int:
        return 244

    async def write_ota(self, data: bytes) -> None:
        self.data += data

    def resubscribe(self) -> None: ...


class Ota(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.br = BoardBridge(on_hit=lambda h: None, on_event=self.events.append)
        self.br.fw.latest = "1.7.8"
        self.br.fw.checked_at = time.time()
        self.br.fw.image = lambda chip, ver: IMG
        self.br.start()
        time.sleep(0.2)
        self.link = FakeLink()
        self.s = self.add(self.link, "1.7.6")
        self._orig = (B.OTA_DRAIN_S,)
        B.OTA_DRAIN_S = 0.05

    def tearDown(self):
        B.OTA_DRAIN_S = self._orig[0]
        self.br.stop()

    def on_loop(self, fn):
        out, done = [], threading.Event()

        def run():
            try:
                out.append(fn())
            finally:
                done.set()
        self.br.post(run)
        self.assertTrue(done.wait(3))
        return out[0] if out else None

    def add(self, link, fw):
        info = BoardInfo(link.id, link.name, "BLE", STREAMING, chip="esp32c5", fw=fw, ota_capable=True)
        s = _Session(link, info)
        s.ready = True
        self.on_loop(lambda: self.br.sessions.__setitem__(link.id, s))
        return s

    def line(self, s, text):
        self.on_loop(lambda: self.br._parse_line(s, text))

    def wait(self, cond, t=5.0):
        end = time.time() + t
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def job(self):
        return self.br.ota_jobs.get(self.s.info.key)

    def test_full_update(self):
        self.assertEqual(self.on_loop(lambda: self.br._updatable(self.s)), "")
        r = self.br.request_update(None)
        self.assertEqual(r["queued"], 1)
        self.assertTrue(self.wait(lambda: f"ota begin {len(IMG)}" in self.link.sent), self.link.sent)
        self.assertIn("stop", self.link.sent)
        self.assertTrue(self.s.sd_hold)
        self.line(self.s, "WD:OTA ready window=8192 size=10240")
        self.assertTrue(self.wait(lambda: len(self.link.data) == 8192))
        time.sleep(0.2)
        self.assertEqual(len(self.link.data), 8192)          # never past the window unacked
        acked = 0
        while acked < len(IMG):
            acked = min(len(IMG), acked + 4096)
            self.line(self.s, f"WD:OTA ack={acked}")
            self.assertTrue(self.wait(lambda: len(self.link.data) >= min(len(IMG), acked + 4096) or
                                      len(self.link.data) == len(IMG)))
        self.assertEqual(bytes(self.link.data), IMG)
        self.assertTrue(self.wait(lambda: "ota end" in self.link.sent))
        self.line(self.s, "WD:OTA done")
        self.assertEqual(self.job().state, "restarting")
        self.assertTrue(self.wait(lambda: self.link.closed, 3))
        # back on the new version
        link2 = FakeLink()
        s2 = self.add(link2, None)
        self.line(s2, "WD:CAPS chip=esp32c5 fw=1.7.8 ota=1 bands=2g,5g chans=1,6,11")
        self.assertEqual(self.job().state, "done")
        self.assertTrue(any("updated to WardriveESP 1.7.8" in e for e in self.events), self.events)

    def test_error_retries_then_gives_up_on_no_slot(self):
        self.br.request_update(None)
        self.assertTrue(self.wait(lambda: any(c.startswith("ota begin") for c in self.link.sent)))
        self.line(self.s, "WD:OTA error=busy")
        self.assertEqual(self.job().state, "queued")
        self.assertFalse(self.s.sd_hold)                       # scanning again while it waits
        self.assertTrue(self.wait(lambda: sum(c.startswith("ota begin") for c in self.link.sent) == 2, 8))
        self.line(self.s, "WD:OTA error=no_update_slot")
        self.assertEqual(self.job().state, "failed")
        self.assertIn("USB flash", self.job().msg)

    def test_current_and_partner_boards_are_left_alone(self):
        self.s.info.fw = "1.7.8"
        self.assertIsNone(self.on_loop(lambda: self.br._updatable(self.s)))
        self.s.info.fw, self.s.info.partner = "1.7.6", True
        self.assertIsNone(self.on_loop(lambda: self.br._updatable(self.s)))
        self.s.info.partner, self.s.info.ota_capable = False, False
        self.assertEqual(self.on_loop(lambda: self.br._updatable(self.s)), "flash")
        self.assertEqual(self.br.request_update(None)["queued"], 0)


if __name__ == "__main__":
    unittest.main()
