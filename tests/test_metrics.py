import json
import sqlite3
import unittest

from backend.metrics import DAY, compact, diagnose, record, setup


class Metrics(unittest.TestCase):
    def test_http_error_is_not_an_official_outage_claim(self):
        self.assertEqual(diagnose({"chat_status": 502})[0], "target_response")
        self.assertEqual(diagnose({"selected": False})[0], "configuration")
        self.assertIsNone(diagnose({"chat_status": 200, "control_status": 204}))

    def test_causes(self):
        self.assertIsNone(diagnose({"gateway": None, "loss": 100}))
        for sample, cause in [
            ({"failed": 1, "healthy": 2}, "single"),
            ({"failed": 2, "gateway": 230}, "local"),
            ({"failed": 2, "gateway": 2, "retrans": 20}, "shared"),
            ({"failed": 2, "gateway": None}, "unknown"),
            ({"chat_status": 0, "control": 230}, "target_path"),
        ]:
            self.assertEqual(diagnose(sample)[0], cause)

    def test_retention_and_recovery(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        setup(db)
        db.executescript("CREATE TABLE events(data TEXT);CREATE TABLE gaps(at REAL);")
        now = 300 * 10000
        record(db, now, {"failed": 1, "healthy": 2, "retrans": 10})
        record(db, now + 3, {"failed": 0, "retrans": 7})

        def count(table):
            return db.execute("SELECT count(*) FROM " + table).fetchone()[0]

        compact(db, now + 7 * DAY)
        self.assertEqual(count("samples"), 2)
        compact(db, now + 7 * DAY + 300)
        self.assertEqual(count("samples"), 0)
        self.assertEqual(
            json.loads(db.execute("SELECT data FROM trend").fetchone()[0])["retrans"],
            17,
        )
        compact(db, now + 31 * DAY)
        self.assertEqual(count("trend"), 0)
        self.assertEqual(count("incidents"), 1)
        compact(db, now + 91 * DAY)
        self.assertEqual(count("incidents"), 0)

    def test_long_query_does_not_double_count(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from backend.metrics import read_history

        with TemporaryDirectory() as temp:
            root = Path(temp)
            db = sqlite3.connect(root / "monitor.sqlite")
            try:
                setup(db)
                db.executescript(
                    "CREATE TABLE events(data TEXT);CREATE TABLE gaps(at REAL);"
                )
                now = DAY * 40
                for i in range(100):
                    record(db, now + i * 3, {"retrans": 2, "socks": 10})
                compact(db, now + 301)
                compact(db, now + 302)
                record(db, now + 303, {"retrans": 9, "socks": 30})
                for span in (900, DAY, 30 * DAY):
                    data = read_history(root, span, now + 304)
                    self.assertEqual(sum(r["retrans"] for r in data["points"]), 209)
                    self.assertEqual(data["latest"]["socks"], 30)
            finally:
                db.close()
