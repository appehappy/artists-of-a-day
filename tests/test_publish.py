import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import publish  # noqa: E402

KEYS = [["post1", "aaa"], ["post1", "bbb"], ["post2", "ccc"]]


class ExploreStatusTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "galaxy.json"
        patcher = mock.patch.object(publish, "EXPLORE", {"Constellation": self.path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def build(self, keys, days_old=0):
        self.path.write_text(json.dumps({"count": len(keys), "keys": publish.keys_digest(keys)}))
        then = time.time() - days_old * 86400
        os.utime(self.path, (then, then))

    def test_up_to_date(self):
        self.build(KEYS)
        self.assertIsNone(publish.explore_status(KEYS))

    def test_missing(self):
        self.assertIn("hasn't been built", publish.explore_status(KEYS))

    def test_new_works_wait_a_week(self):
        self.build(KEYS[:2], days_old=3)
        with mock.patch("builtins.print"):
            self.assertIsNone(publish.explore_status(KEYS))
        self.build(KEYS[:2], days_old=8)
        self.assertIn("lacks 1 new works", publish.explore_status(KEYS))

    def test_reordered_works_rebuild_at_once(self):
        self.build([KEYS[1], KEYS[0]])
        self.assertIn("wrong ones", publish.explore_status(KEYS))

    def test_works_removed_rebuild_at_once(self):
        self.build(KEYS)
        self.assertIn("wrong ones", publish.explore_status(KEYS[:2]))

    def test_older_builds_without_a_digest_go_by_count(self):
        self.path.write_text(json.dumps({"count": 3}))
        self.assertIsNone(publish.explore_status(KEYS))


if __name__ == "__main__":
    unittest.main()
