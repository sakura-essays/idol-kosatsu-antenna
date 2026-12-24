"""Read-only health classification and exact public release verification.

The collector and publisher remain the only writers of article data.
A publication-only run must not advance the RSS success clock.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen

UTC = dt.timezone.utc
STALE_HOURS = 10
PUBLIC_BASE = "https://sakura-essays.github.io/idol-kosatsu-antenna/"
HEALTH_PATH = "update-health.json"
CORE_FILES = ("index.html", "data.js", "core.js", "app.js", "style.css")


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo else None
    except ValueError:
        return None


def utc_now():
    return dt.datetime.now(UTC)


def feed_counts(status):
    counts = collections.Counter(row.get("status") for row in status.get("feeds", []))
    return {
        "successful": counts["ok"] + counts["unchanged"],
        "failed": counts["error"],
        "deferred": counts["deferred"] + counts["deferred_budget"],
        "observed": sum(counts.values()),
    }


def classify(health, now):
    """Recalculate on every check, not just at publication time."""
    success = timestamp(health.get("last_rss_success_at"))
    counts = health.get("feed_counts") or {}
    good, bad = counts.get("successful", 0), counts.get("failed", 0)
    if health.get("last_collection_result") == "success" and bad and bad >= good:
        return "critical", "At least half of actually attempted feeds failed"
    if success is None:
        return "unknown", "No verified successful RSS collection"
    age = now - success
    if age < -dt.timedelta(minutes=5):
        return "unknown", "RSS timestamp is in the future"
    if age >= dt.timedelta(hours=STALE_HOURS):
        return "critical", f"RSS success is at least {STALE_HOURS} hours old"
    if health.get("last_collection_result") != "success" or bad or not good:
        return "degraded", "Partial feed errors or no usable collection"
    return "healthy", "RSS collection within freshness threshold"


def make_health(previous, status, *, result, completed_at, now, run_id, run_attempt, event,
                repository):
    # The collector may exit zero with feed-level failures; preserve the prior
    # success clock for zero attempts or broad failure.
    completed = timestamp(completed_at)
    attempted = timestamp(status.get("attempted_at"))
    if result not in ("success", "skipped"):
        raise ValueError(f"Unexpected collector result: {result}")
    if result == "success" and (
        not completed or not attempted or attempted > completed or completed > now + dt.timedelta(minutes=5)
    ):
        raise ValueError("Collector completion or status timestamp is missing or invalid")
    counts = feed_counts(status) if result == "success" else previous.get("feed_counts", feed_counts(status))
    last_success = previous.get("last_rss_success_at")
    if result == "success" and counts["successful"] > counts["failed"]:
        last_success = completed.isoformat()
    health = {
        "schema_version": 1,
        "run_id": str(run_id),
        "run_attempt": str(run_attempt),
        "trigger": event,
        "mode": "collect" if result == "success" else "publish",
        "generated_at": now.isoformat(),
        "last_rss_success_at": last_success,
        "last_rss_completed_at": completed.isoformat() if result == "success" else previous.get("last_rss_completed_at"),
        "last_rss_attempted_at": attempted.isoformat() if result == "success" else previous.get("last_rss_attempted_at"),
        "last_observed_status_at": status.get("attempted_at"),
        "last_collection_result": result if result == "success" else previous.get("last_collection_result"),
        "feed_counts": counts,
        "target_enabled_feeds": status.get("metrics", {}).get("enabled_feeds"),
        "publication_verification_jobs_url": (
            f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/attempts/{run_attempt}/jobs"
        ),
    }
    health["rss_status"], health["rss_reason"] = classify(health, now)
    return health


def sha256(body):
    return hashlib.sha256(body).hexdigest()


def release_files(dist):
    # The initial catalogue and its archive chunks are verified, with the
    # entrypoint and essential scripts. Do not crawl individual author pages.
    paths = list(CORE_FILES) + sorted(
        p.relative_to(dist).as_posix() for p in (dist / "archive-data").glob("articles-*.js")
    )
    return {path: sha256((dist / path).read_bytes()) for path in paths}


def read_json(path, default=None):
    if not path.exists() and default is not None:
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def record(root, env, now):
    state = root / "state" / HEALTH_PATH
    dist = root / "dist"
    health = make_health(
        read_json(state, {}), read_json(root / "state" / "status.json"),
        result=env["RSS_RESULT"], completed_at=env.get("RSS_COMPLETED_AT"),
        now=now, run_id=env["GITHUB_RUN_ID"], run_attempt=env["GITHUB_RUN_ATTEMPT"],
        event=env["GITHUB_EVENT_NAME"], repository=env["GITHUB_REPOSITORY"],
    )
    health["public_files_sha256"] = release_files(dist)
    body = json.dumps(health, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    state.write_text(body, encoding="utf-8")
    (dist / HEALTH_PATH).write_text(body, encoding="utf-8")
    print(f"RSS health: {health['rss_status']}; last success: {health['last_rss_success_at']}")
    if health["rss_status"] in ("critical", "unknown"):
        # Keep archive-only publication available; the external watch reports
        # stale RSS independently of the publisher's job conclusion.
        print(f"::warning::{health['rss_reason']}")
    return health


def get_public(base, path, nonce):
    request = Request(f"{base.rstrip('/')}/{path}?health={nonce}", headers={
        "User-Agent": "Idol-Antenna-Health/1.0",
        "Cache-Control": "no-cache",
    })
    with urlopen(request, timeout=10) as response:
        return response.read()


def verify(dist, base=PUBLIC_BASE, *, fetch=get_public, sleep=time.sleep, attempts=3):
    # Use the local release, never a remote manifest as the expected value.
    expected = release_files(dist)
    expected[HEALTH_PATH] = sha256((dist / HEALTH_PATH).read_bytes())
    def check(path, digest, nonce):
        try:
            if sha256(fetch(base, path, nonce)) != digest:
                return path, "digest mismatch"
            return path, None
        except (OSError, ValueError) as exc:
            return path, f"{type(exc).__name__}: {exc}"
    for attempt in range(attempts):
        nonce = f"{time.time_ns()}-{attempt}"
        with ThreadPoolExecutor(max_workers=6) as pool:
            errors = dict(pool.map(lambda pair: check(*pair, nonce), expected.items()))
        # Verify the marker again at the end so a new release during the
        # parallel fetch cannot masquerade as one coherent snapshot.
        _, marker_error = check(HEALTH_PATH, expected[HEALTH_PATH], nonce + "-end")
        if marker_error:
            errors[HEALTH_PATH] = marker_error
        pending = {p: error for p, error in errors.items() if error}
        if not pending:
            print(f"Verified {len(expected)} live files against this release")
            return True
        print(f"Verification attempt {attempt + 1}: {list(pending.items())}")
        if attempt + 1 < attempts:
            sleep(10)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("record", "verify"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
        if name == "verify":
            cmd.add_argument("--base", default=PUBLIC_BASE)
    check = sub.add_parser("check")
    check.add_argument("--health", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "record":
        record(args.root, os.environ, utc_now())
        return 0
    if args.command == "verify":
        return 0 if verify(args.root / "dist", args.base) else 1
    try:
        health = read_json(args.health)
        status, reason = classify(health, utc_now())
        print(json.dumps({"rss_status": status, "reason": reason,
                          "last_rss_success_at": health.get("last_rss_success_at")}))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(json.dumps({"rss_status": "unknown", "reason": str(exc)}))
        return 2
    return 1 if status == "critical" else 2 if status == "unknown" else 0


if __name__ == "__main__":
    sys.exit(main())
