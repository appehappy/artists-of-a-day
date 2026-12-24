import csv
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aotd import dates, review

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import refresh  # noqa: E402

MATCH_FIELDS = ["slug", "name", "status", "qid", "wikidata_label", "description", "score", "reasons",
                "parsed_birth", "wikidata_birth"]


class ReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.matches, self.years = Path(tmp.name) / "m.csv", Path(tmp.name) / "y.csv"
        review.write(self.matches, [
            dict.fromkeys(MATCH_FIELDS, "") | {"slug": s, "name": s, "status": st, "qid": q, "score": "4.0"}
            for s, st, q in [("ann", "auto", "Q1"), ("mike", "needs_review", "Q2"), ("zoe", "needs_review", "Q3")]],
            MATCH_FIELDS)
        review.write(self.years, [
            dict.fromkeys(dates.FIELDS, "") | {"post_id": "p", "url_hash": h, "title": t, "year": "1965",
                                               "source": "research", "status": "needs_review", "artist": "ann"}
            for h, t in [("a", "Dawn, \"I\""), ("b", "Dawn, \"I\""), ("c", "Dusk")]], dates.FIELDS)
        for name, path in (("MATCHES", self.matches), ("YEARS", self.years)):
            patcher = mock.patch.object(review, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript((Path(review.__file__).parent / "schema.sql").read_text())
        db.execute("INSERT INTO posts (id, published, url, title, kind, labels, content_html, content_text, flags) "
                   "VALUES ('p', '2020-05-01T03:00:00', 'https://blog/p', 't', 'artist', '[]', '', '', '[]')")
        self.archive = review.Archive(db)

    def rows(self, path):
        with open(path, newline="") as f:
            return list(csv.DictReader(f))

    def decide_date(self, title, status, value=None):
        row = next(r for r in self.rows(self.years) if r["title"] == title)
        return review.decide(self.archive, review.date_id(row), status, value)

    def test_wrong_match_changes_only_its_status(self):
        before = self.rows(self.matches)
        review.decide(self.archive, "match/mike", "wrong")
        before[1]["status"] = "wrong"
        self.assertEqual(self.rows(self.matches), before)

    def test_confirming_someone_else_records_them(self):
        review.decide(self.archive, "match/mike", "confirmed", "Q99",
                      {"label": "Mike H.", "description": "painter", "birth": 1970})
        row = self.rows(self.matches)[1]
        self.assertEqual((row["status"], row["qid"], row["wikidata_label"], row["wikidata_birth"]),
                         ("confirmed", "Q99", "Mike H.", "1970"))

    def test_bad_qid_saves_nothing(self):
        before = self.matches.read_bytes()
        for value in ("", None, "mike", "Q2 Q3"):
            with self.assertRaises(review.ReviewError):
                review.decide(self.archive, "match/mike", "confirmed", value)
        self.assertEqual(self.matches.read_bytes(), before)

    def test_date_covers_every_copy_of_the_work(self):
        self.decide_date('Dawn, "I"', "confirmed", "c.1963")
        self.assertEqual([(r["status"], r["year"]) for r in self.rows(self.years)],
                         [("confirmed", "c.1963")] * 2 + [("needs_review", "1965")])

    def test_years_the_pipeline_would_ignore_are_refused(self):
        before = self.years.read_bytes()
        for value in ("", "soon", "2021", "2019-2024"):
            with self.assertRaises(review.ReviewError, msg=value):
                self.decide_date("Dusk", "confirmed", value)
        self.assertEqual(self.years.read_bytes(), before)
        self.decide_date("Dusk", "confirmed", "2020")

    def test_undo_restores_the_file(self):
        before = self.years.read_bytes()
        review.undo(self.decide_date('Dawn, "I"', "confirmed", "1950s"))
        self.assertEqual(self.years.read_bytes(), before)

    def test_undo_leaves_a_row_changed_since(self):
        done = review.decide(self.archive, "match/mike", "wrong")
        rows, fields = review.read(self.matches)
        rows[1]["status"] = "confirmed"
        review.write(self.matches, rows, fields)
        with self.assertRaises(review.ReviewError):
            review.undo(done)
        self.assertEqual(self.rows(self.matches)[1]["status"], "confirmed")

    def test_a_row_is_decided_once(self):
        review.decide(self.archive, "match/mike", "wrong")
        with self.assertRaises(review.ReviewError):
            review.decide(self.archive, "match/mike", "confirmed", "Q2")

    def test_counts_are_in_items(self):
        self.decide_date("Dusk", "wrong")
        self.assertEqual(review.counts(), {"match": {"waiting": 2, "reviewed": 0},
                                           "date": {"waiting": 1, "reviewed": 1}})

    def test_rewriting_the_real_files_changes_nothing(self):
        for path in (review.CURATION_DIR / "wikidata_matches.csv", dates.ARTWORK_YEARS):
            copy = self.matches.with_name(path.name)
            review.write(copy, *review.read(path))
            self.assertEqual(copy.read_bytes(), path.read_bytes())


class CurationChangedTest(unittest.TestCase):
    def test_edits_since_the_build_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "curation").mkdir()
            db, facts = tmp / "db", tmp / "facts.json"
            matches, years = (tmp / "curation" / n for n in ("wikidata_matches.csv", "artwork_years.csv"))
            for path, t in ((matches, 100), (facts, 110), (years, 120), (db, 200)):
                path.touch()
                os.utime(path, (t, t))
            with mock.patch.multiple(refresh, CURATION_DIR=tmp / "curation", DB_PATH=db, FACTS=facts):
                self.assertEqual(refresh.curation_changed(), [])
                os.utime(matches, (150, 150))   # confirmed mid-refresh, after its facts were written
                self.assertEqual(refresh.curation_changed(), ["wikidata_matches.csv"])
                os.utime(years, (300, 300))
                self.assertEqual(refresh.curation_changed(), ["artwork_years.csv", "wikidata_matches.csv"])


if __name__ == "__main__":
    unittest.main()
