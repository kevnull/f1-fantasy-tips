"""Offline tests for race identity + deadlines. Run: python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import openf1  # noqa: E402

M = [  # (key, date_start, meeting_name, location, country_name, country_code)
    (1, "2026-02-11", "Pre-Season Testing", "Sakhir", "Bahrain", "BRN"),
    (2, "2026-03-06", "Australian Grand Prix", "Melbourne", "Australia", "AUS"),
    (3, "2026-06-05", "Monaco Grand Prix", "Monaco", "Monaco", "MON"),
    (4, "2026-06-12", "Barcelona-Catalunya Grand Prix", "Barcelona", "Spain", "ESP"),
    (5, "2026-06-26", "Austrian Grand Prix", "Spielberg", "Austria", "AUT"),
    (6, "2026-09-11", "Spanish Grand Prix", "Madrid", "Spain", "ESP"),
    (7, "2026-10-02", "Bahrain Grand Prix", "Sepang", "Malaysia", "MAL"),
    (8, "2026-10-23", "United States Grand Prix", "Austin", "United States", "USA"),
    (9, "2026-10-30", "Mexico City Grand Prix", "Mexico City", "Mexico", "MEX"),
    (10, "2026-11-06", "São Paulo Grand Prix", "São Paulo", "Brazil", "BRA"),
    (11, "2026-11-19", "Las Vegas Grand Prix", "Las Vegas", "United States", "USA"),
]
SESSIONS = {
    9: [("Practice 1", "2026-10-30T18:30:00+00:00"), ("Qualifying", "2026-10-31T22:00:00+00:00"),
        ("Race", "2026-11-01T20:00:00+00:00")],
    10: [("Practice 1", "2026-11-06T14:30:00+00:00"), ("Sprint Qualifying", "2026-11-06T18:30:00+00:00"),
         ("Sprint", "2026-11-07T14:00:00+00:00"), ("Qualifying", "2026-11-07T18:00:00+00:00"),
         ("Race", "2026-11-08T17:00:00+00:00")],
}


def fake_get(path):
    if path.startswith("meetings"):
        return [{"meeting_key": k, "date_start": f"{d}T10:00:00+00:00", "meeting_name": n, "location": l,
                 "country_name": c, "country_code": cc, "year": 2026, "gmt_offset": "-06:00:00"}
                for k, d, n, l, c, cc in M]
    key = int(path.split("=")[1])
    return [{"session_name": n, "date_start": d, "gmt_offset": "-03:00:00" if key == 10 else "-06:00:00"}
            for n, d in SESSIONS.get(key, [])]


class OpenF1Test(unittest.TestCase):
    def setUp(self):
        openf1._get = fake_get
        openf1._meetings_cache.clear()
        openf1._sessions_cache.clear()
        openf1._failed.clear()

    def key(self, name):
        m = openf1.find_meeting(name, 2026)
        return m and m["meeting_key"]

    def test_rounds_skip_testing(self):
        ms = openf1.meetings(2026)
        self.assertEqual(ms[0]["meeting_name"], "Australian Grand Prix")
        self.assertEqual(ms[0]["round"], 1)
        self.assertEqual({m["round"] for m in ms}, set(range(1, 11)))

    def test_2026_duplicate_names_resolve_to_one_meeting(self):
        self.assertEqual(self.key("Mexican Grand Prix"), 9)
        self.assertEqual(self.key("Mexico City GP"), 9)
        self.assertEqual(self.key("Spanish GP"), 6)
        self.assertEqual(self.key("Spanish GP (Madrid)"), 6)
        self.assertEqual(self.key("Barcelona GP"), 4)
        self.assertEqual(self.key("Bahrain GP (at Sepang, Malaysia)"), 7)
        self.assertEqual(self.key("Bahrain Grand Prix in Malaysia"), 7)

    def test_other_names(self):
        self.assertEqual(self.key("Austrian GP"), 5)       # not Australia
        self.assertEqual(self.key("Monaco GP"), 3)
        self.assertEqual(self.key("United States GP"), 8)  # not Las Vegas
        self.assertEqual(self.key("Las Vegas GP"), 11)
        self.assertEqual(self.key("São Paulo GP"), 10)
        self.assertEqual(self.key("Brazilian GP"), 10)
        self.assertIsNone(self.key("Narnia GP"))

    def test_slug_and_name(self):
        m = openf1.find_meeting("Sao Paulo", 2026)
        self.assertEqual(openf1.display_name(m), "São Paulo GP")
        self.assertEqual(openf1.slug(m), "sao-paulo-gp")

    def test_deadline_normal_weekend_is_qualifying(self):
        d = openf1.deadline(openf1.find_meeting("Mexico City", 2026))
        self.assertEqual(d["deadline_session"], "Qualifying")
        self.assertEqual(d["deadline_utc"], "2026-10-31T22:00:00Z")
        self.assertFalse(d["sprint"])
        self.assertIn("16:00 local", d["deadline"])

    def test_deadline_sprint_weekend_is_sprint(self):
        d = openf1.deadline(openf1.find_meeting("São Paulo", 2026))
        self.assertEqual(d["deadline_session"], "Sprint")
        self.assertEqual(d["deadline_utc"], "2026-11-07T14:00:00Z")
        self.assertTrue(d["sprint"])

    def test_archive_save_replaces_same_race(self):
        import archive
        with tempfile.TemporaryDirectory() as tmp:
            archive.ARCHIVE_DIR = Path(tmp)
            (Path(tmp) / "2026-mexican-grand-prix.json").write_text(json.dumps(
                {"race": "Mexican Grand Prix", "season": 2026, "round": 21}))
            self.assertTrue(archive.migrate())
            s = openf1.stamp({"race": "Mexico City GP", "season": 2026}, openf1.find_meeting("Mexico", 2026))
            p = archive.save(s)
            files = sorted(f.name for f in Path(tmp).glob("*.json"))
            self.assertEqual(files, ["2026-08-mexico-city-gp.json"])
            self.assertEqual(p.name, files[0])
            self.assertEqual(json.loads(p.read_text())["legacy_slugs"], ["mexican-grand-prix"])

    def test_migrate_refuses_duplicates(self):
        import archive
        with tempfile.TemporaryDirectory() as tmp:
            archive.ARCHIVE_DIR = Path(tmp)
            for n in ("Spanish GP", "Spanish GP (Madrid)"):
                (Path(tmp) / f"2026-{archive._legacy_slug(n)}.json").write_text(json.dumps({"race": n, "season": 2026}))
            self.assertFalse(archive.migrate())
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 2)  # untouched

    def test_save_refuses_unstamped(self):
        import archive
        with tempfile.TemporaryDirectory() as tmp:
            archive.ARCHIVE_DIR = Path(tmp)
            self.assertIsNone(archive.save({"race": "Mexico City GP", "season": 2026, "round": 21}))


    def test_fallback_to_season_calendar_when_openf1_empty(self):
        try:
            import season  # noqa: F401  (season.py lands with the 2027 calendar PR)
        except ImportError:
            self.skipTest("season.py not present")
        openf1._get = lambda path: []
        m = openf1.find_meeting("Hungarian GP", 2027)
        self.assertEqual((m["round"], m["source"]), (13, "season.py"))
        s = openf1.stamp({"race": "Hungarian GP", "deadline": "Friday-ish"}, m)
        self.assertEqual((s["season"], s["round"], s["sprint"]), (2027, 13, False))
        self.assertNotIn("deadline", s)  # calendar has no session times; drop the guess
        self.assertEqual(s["identity_source"], "season.py")
        self.assertEqual(openf1.current_meeting(__import__("datetime").date(2027, 1, 10))["round"], 1)

    def test_fallback_when_openf1_unreachable(self):
        try:
            import season  # noqa: F401
        except ImportError:
            self.skipTest("season.py not present")
        def boom(path): raise OSError("blocked")
        openf1._get = boom
        self.assertEqual(openf1.find_meeting("Monaco", 2027)["round"], 8)
        self.assertTrue(openf1.find_meeting("Monaco", 2027)["sprint"])

    def test_fallback_key_rematches_openf1_by_name(self):
        s = {"race": "Mexico City GP", "season": 2026, "meeting_key": "cal-2026-19"}
        self.assertEqual(openf1.meeting_for(s)["meeting_key"], 9)


if __name__ == "__main__":
    unittest.main()
