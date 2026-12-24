import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from update_health import (CORE_FILES, HEALTH_PATH, classify, make_health, record,
                           release_files, verify)

NOW = dt.datetime(2026, 12, 24, 15, tzinfo=dt.timezone.utc)
START = NOW - dt.timedelta(minutes=10)
END = NOW - dt.timedelta(minutes=1)


def status(*states):
    return {"attempted_at": START.isoformat(),
            "feeds": [{"status": state} for state in states],
            "metrics": {"enabled_feeds": len(states)}}


def health(previous, report, result="success", completed=END, now=NOW):
    return make_health(previous, report, result=result,
                       completed_at=completed.isoformat() if completed else None,
                       now=now, run_id=123, run_attempt=1, event="schedule",
                       repository="example/idol")


class HealthTests(unittest.TestCase):
    def test_success_counts_deferred_separately(self):
        h = health({}, status("ok", "unchanged", "deferred", "deferred", "error"))
        self.assertEqual(h["last_rss_success_at"], END.isoformat())
        self.assertEqual(h["feed_counts"], dict(successful=2, failed=1, deferred=2, observed=5))
        self.assertEqual(h["rss_status"], "degraded")
        self.assertIn("/runs/123/attempts/1/jobs", h["publication_verification_jobs_url"])

    def test_publish_only_never_advances_collection(self):
        previous = health({}, status("ok"))
        h = health(previous, status("error"), result="skipped", completed=None,
                   now=NOW + dt.timedelta(hours=2))
        self.assertEqual(h["mode"], "publish")
        for key in ("last_rss_success_at", "last_rss_completed_at", "last_rss_attempted_at", "feed_counts"):
            self.assertEqual(h[key], previous[key])
        self.assertEqual(h["rss_status"], "healthy")

    def test_old_success_becomes_stale_without_a_new_publish(self):
        h = health({}, status("ok"))
        self.assertEqual(classify(h, END + dt.timedelta(hours=10))[0], "critical")
        self.assertEqual(classify(h, END + dt.timedelta(hours=9))[0], "healthy")

    def test_broad_feed_failure_does_not_reset_success(self):
        previous = health({}, status("ok"), completed=START)
        h = health(previous, status("ok", "error", "error", "deferred"))
        self.assertEqual(h["last_rss_success_at"], START.isoformat())
        self.assertEqual(h["last_rss_completed_at"], END.isoformat())
        self.assertEqual(h["rss_status"], "critical")

    def test_no_attempts_does_not_reset_success(self):
        previous = health({}, status("ok"), completed=START)
        h = health(previous, status("deferred"))
        self.assertEqual(h["last_rss_success_at"], START.isoformat())
        self.assertEqual(h["rss_status"], "degraded")

    def test_unknown_initial_publish_only(self):
        h = health({}, status("ok"), result="skipped", completed=None)
        self.assertIsNone(h["last_rss_success_at"])
        self.assertEqual(h["rss_status"], "unknown")

    def test_invalid_collection_timestamp(self):
        with self.assertRaises(ValueError):
            health({}, status("ok"), completed=START - dt.timedelta(seconds=1))

    def test_future_clock_is_not_healthy(self):
        h = health({}, status("ok"))
        self.assertEqual(classify(h, END - dt.timedelta(hours=1))[0], "unknown")

    def test_record_and_verify_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dist = root / "dist"
            (root / "state").mkdir()
            (dist / "archive-data").mkdir(parents=True)
            for name in CORE_FILES:
                (dist / name).write_text(name)
            (dist / "archive-data/articles-1.js").write_text("archive")
            (root / "state/status.json").write_text(json.dumps(status("ok")))
            env = {"RSS_RESULT": "success", "RSS_COMPLETED_AT": END.isoformat(),
                   "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
                   "GITHUB_EVENT_NAME": "schedule", "GITHUB_REPOSITORY": "example/idol"}
            h = record(root, env, NOW)
            self.assertEqual(h["public_files_sha256"], release_files(dist))
            self.assertEqual((root / "state" / HEALTH_PATH).read_bytes(), (dist / HEALTH_PATH).read_bytes())

            def good(base, name, nonce):
                return (dist / name).read_bytes()

            self.assertTrue(verify(dist, fetch=good, sleep=lambda _: None))

            def stale(base, name, nonce):
                return b"old" if name == "archive-data/articles-1.js" else good(base, name, nonce)

            self.assertFalse(verify(dist, fetch=stale, sleep=lambda _: None, attempts=2))

            def transient(base, name, nonce):
                if nonce.endswith("-0") and name == "index.html":
                    raise OSError("temporary")
                return good(base, name, nonce)

            self.assertTrue(verify(dist, fetch=transient, sleep=lambda _: None, attempts=2))

            def changed_marker(base, name, nonce):
                return b"other" if name == HEALTH_PATH and nonce.endswith("-end") else good(base, name, nonce)

            self.assertFalse(verify(dist, fetch=changed_marker, sleep=lambda _: None, attempts=1))


if __name__ == "__main__":
    unittest.main()
