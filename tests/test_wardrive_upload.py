"""Wardrive uploads: every site gets every row, waiting runs go out together, and a
site's "wait N s" cooldown is waited out instead of failing the upload."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from wdgwars_uploader.wardrive import service
from wdgwars_uploader.wardrive.service import Wardriver, cooldown_s


def _svc(d: Path, runs: dict[str, list[dict]]) -> Wardriver:
    s = Wardriver.__new__(Wardriver)
    s.dir = d
    s._lock = threading.RLock()
    s.last_upload = {}
    s.index = {"runs": {}}
    for name, rows in runs.items():
        (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        s.index["runs"][name] = {"rows": len(rows)}
    return s


def _row(mac: str, t: float) -> dict:
    return {"mac": mac, "ssid": "x", "auth": "[WPA2]", "t": t, "ch": 6, "rssi": -60,
            "lat": 37.0, "lon": -122.0, "alt": 0, "acc": 5, "type": "WIFI"}


class Uploads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        old = time.time() - 30 * 86400
        self.runs = {
            "run-a.jsonl": [_row("aa:aa:aa:aa:aa:01", old), _row("aa:aa:aa:aa:aa:01", old + 60), {}],
            "run-b.jsonl": [_row("aa:aa:aa:aa:aa:01", time.time()), _row("aa:aa:aa:aa:aa:02", time.time())],
            "run-c.jsonl": [{}],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_site_gets_every_row_in_one_file(self):
        for target in service.TARGETS:
            s = _svc(self.d, self.runs)
            files = []
            out = s.upload(target, "", lambda gz, fn: (files.append(gz), (True, "ok"))[1])
            self.assertEqual(len(files), 1, target)
            self.assertTrue(out.startswith("4 rows sent"), (target, out))   # old rows and repeats included
            for name, rows in self.runs.items():
                self.assertEqual(s.index["runs"][name][target], len(rows), (target, name))
            self.assertEqual(s.upload(target, "", lambda gz, fn: (True, "ok")), "nothing new")

    def test_cooldown_is_waited_out(self):
        s = _svc(self.d, self.runs)
        replies = [(False, "Cooldown — wait 54s before uploading again."), (True, "imported=4")]
        slept = []
        with patch.object(service, "_sleep", slept.append):
            out = s.upload("wdgwars", "", lambda gz, fn: replies.pop(0))
        self.assertEqual(slept, [56])
        self.assertEqual(out, "4 rows sent (imported=4)")

    def test_failure_keeps_unsent_runs(self):
        s = _svc(self.d, self.runs)
        with patch.object(service, "MAX_FILE_ROWS", 2):
            calls = iter([(True, "ok"), (False, "HTTP 500")])
            out = s.upload("wdgwars", "", lambda gz, fn: next(calls))
        self.assertEqual(out, "2 rows sent, then failed: HTTP 500")
        self.assertEqual(s.index["runs"]["run-a.jsonl"]["wdgwars"], 3)
        self.assertNotIn("wdgwars", s.index["runs"]["run-b.jsonl"])

    def test_cooldown_parse(self):
        self.assertEqual(cooldown_s("Cooldown — wait 54s before uploading again."), 56)
        self.assertEqual(cooldown_s("Cooldown, wait 999 s"), service.COOLDOWN_MAX_S)
        self.assertIsNone(cooldown_s("HTTP 500"))
        self.assertIsNone(cooldown_s(""))


if __name__ == "__main__":
    unittest.main()
