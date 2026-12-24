"""Bring the archive up to date with the blog in one command.

Fetches posts updated since the newest one in the database (an incremental
snapshot), then reruns every pipeline step. Each step skips work that's already
done, so a run with a few new posts takes minutes:

  fetch_feed --since → build_db → download_images → make_thumbs → extract_colors
  → embed_images → match_wikidata → match_artwork_years → build_db (merge) → analyze_embeddings
  → classify_media → build_db (merge) → export_site_data

With no new posts it does nothing, unless curation/ has changed since the database was
built (a review, a new override): then it reruns the steps to bring the changes in.

Usage: .venv/bin/python scripts/refresh.py [--force]   (--force: rebuild whatever has changed)
"""
import argparse
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from aotd.config import CURATION_DIR, DB_PATH, DERIVED_DIR, RAW_DIR  # noqa: E402

VENV_PY = ROOT / ".venv" / "bin" / "python"
FACTS = DERIVED_DIR / "wikidata_artists.json"   # written by match_wikidata.py


def run(script, *args):
    print(f"\n── {script} {' '.join(args)}", flush=True)
    start = time.time()
    result = subprocess.run([str(VENV_PY), str(ROOT / "scripts" / script), *args], cwd=ROOT)
    if result.returncode != 0:
        sys.exit(f"{script} failed (exit {result.returncode}); fix it and re-run refresh.py")
    print(f"   ({time.time() - start:.0f}s)")


def snapshot_state():
    db = sqlite3.connect(DB_PATH)
    state = {
        "latest": db.execute("SELECT max(updated) FROM posts").fetchone()[0],
        "posts": {r[0]: r[1] for r in db.execute("SELECT id, updated FROM posts")},
    }
    db.close()
    return state


def curation_changed():
    """Curation files edited since the database was built. The pipeline's own writes to
    them come before its last build_db, so they don't count."""
    built = {p.name: DB_PATH.stat().st_mtime for p in CURATION_DIR.iterdir()
             if p.suffix in (".csv", ".json")}
    # A match confirmed mid-refresh is in the database without its facts, which
    # match_wikidata.py fetches: so that file is compared with the facts.
    if "wikidata_matches.csv" in built and FACTS.exists():
        built["wikidata_matches.csv"] = min(DB_PATH.stat().st_mtime, FACTS.stat().st_mtime)
    return sorted(name for name, t in built.items() if (CURATION_DIR / name).stat().st_mtime > t)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--force", action="store_true", help="rebuild even if nothing is new")
    args = ap.parse_args()
    if not DB_PATH.exists():
        sys.exit("No database yet: run fetch_feed.py and build_db.py once first (see README).")
    if not VENV_PY.exists():
        sys.exit("No .venv: see requirements.txt for setup.")

    before = snapshot_state()
    feed_dir = RAW_DIR / "feed"
    existing = {p.name for p in feed_dir.iterdir()}
    run("fetch_feed.py", "--since", before["latest"])
    edits = curation_changed()
    if not args.force and not edits and {p.name for p in feed_dir.iterdir()} == existing:
        print("\nAlready up to date.")
        return
    if edits:
        print(f"\nBringing in changes to {', '.join(edits)}")

    run("build_db.py")
    run("download_images.py")
    run("make_thumbs.py")
    run("extract_colors.py")
    run("embed_images.py")
    run("match_wikidata.py", "--fuzzy-minutes", "3")
    run("match_artwork_years.py")     # Wikidata dates for new artists' works
    run("build_db.py")               # merge Wikidata facts, artwork dates, colours
    run("analyze_embeddings.py")     # needs the merged db for image kinds and posts
    run("classify_media.py")         # medium per artwork, from the same embeddings
    run("build_db.py")               # merge new image kinds and similar works
    run("export_site_data.py")

    after = snapshot_state()
    new = [p for p in after["posts"] if p not in before["posts"]]
    edited = [p for p, u in after["posts"].items() if p in before["posts"] and u != before["posts"][p]]
    db = sqlite3.connect(DB_PATH)
    print(f"\nDone: {len(new)} new posts, {len(edited)} edited.")
    for pid in new:
        print("  +", db.execute("SELECT title FROM posts WHERE id = ?", (pid,)).fetchone()[0])
    db.close()


if __name__ == "__main__":
    main()
