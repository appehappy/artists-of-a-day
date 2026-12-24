"""Put what refresh.py made online, so the hosted site keeps up with the blog.

Each step does nothing when there's nothing to do, so it's safe to run at any time
(the daily refresh runs it after refresh.py):

  1. Explore: rebuild the Constellation and Colour maps (build_fields.py, then
     build_colourmaps.py) once new works have waited a week for them. Rebuild at once if
     artworks.json no longer starts with the works they were built from, because their
     files are indexed by row and would show the wrong works.
  2. Curation: commit the files the pipeline writes (WRITTEN below) on main, and push.
  3. Deploy: when the site data, Explore or the code has changed since the last
     deploy, upload new images (upload_images.sh), then build and deploy the pages
     (deploy_archive.sh). Not while site/, aotd/ or scripts/ have uncommitted changes,
     so work in progress never goes live: it prints "Not deployed: …" instead.

Usage: .venv/bin/python scripts/publish.py [--dry-run] [--rebuild-explore] [--deploy]
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VENV_PY = ROOT / ".venv" / "bin" / "python"
SITE_DATA = ROOT / "site" / "public" / "data"
FIELDS = ROOT / "site" / "public" / "fields"
EXPLORE = {  # each Explore build: the file that says what it was built from
    "Constellation": FIELDS / "constellation" / "galaxy.json",
    "Colour maps": FIELDS / "maps" / "atlas.json",
}
EXPLORE_MAX_AGE = dt.timedelta(days=7)
WRITTEN = ["curation/wikidata_matches.csv", "curation/artwork_years.csv"]
CODE = ["site", "aotd", "scripts"]  # uncommitted changes here hold back a deploy
STAMP = ROOT / "data" / "last-deploy.json"
# Output lines kept out of the log: the build lists every page (~5,000 lines a deploy,
# enough to push the refresh log past its cap), and spinners repeat their frames.
NOISE = re.compile(r"^\S*\s*[├└│]|^\s*$|^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def keys_digest(keys):
    """As build_fields.keys_digest (not imported: that would load numba for one line)."""
    return hashlib.sha1(json.dumps(keys).encode()).hexdigest()


def git(*args, check=True):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def step(cmd, dry_run):
    shown = [Path(c).relative_to(ROOT) if str(c).startswith(str(ROOT)) else c for c in cmd]
    print(f"\n── {' '.join(str(c) for c in shown)}", flush=True)
    if dry_run:
        print("   (dry run)")
        return
    start = time.time()
    proc = subprocess.Popen([str(c) for c in cmd], cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")
    for line in proc.stdout:  # leave out Astro's line per page and the CLIs' spinners
        line = ANSI.sub("", line)
        if not NOISE.search(line):
            print(line, end="", flush=True)
    if proc.wait():
        sys.exit(f"{Path(cmd[1] if cmd[0] == VENV_PY else cmd[0]).name} failed; see above")
    print(f"   ({time.time() - start:.0f}s)")


def artwork_keys():
    rows = json.loads((SITE_DATA / "artworks.json").read_text())["rows"]
    posts = json.loads((SITE_DATA / "site.json").read_text())["posts"]
    return [[posts[r[0]]["id"], r[1].split("_", 1)[1].split(".")[0]] for r in rows]


def explore_status(keys):
    """Why Explore needs a rebuild now, or None. Notes how many works it lacks."""
    for name, path in EXPLORE.items():
        if not path.exists():
            return f"{name} hasn't been built"
        built = json.loads(path.read_text())
        count = built.get("count", 0)
        if count > len(keys) or ("keys" in built and built["keys"] != keys_digest(keys[:count])):
            return f"{name} was built from a different list of works, so it shows the wrong ones"
        if count < len(keys):
            age = dt.datetime.now() - dt.datetime.fromtimestamp(path.stat().st_mtime)
            if age >= EXPLORE_MAX_AGE:
                return f"{name} is {age.days} days old and lacks {len(keys) - count} new works"
            print(f"{name} lacks {len(keys) - count} new works; rebuilding when it's a week old "
                  f"({(EXPLORE_MAX_AGE - age).days} days)")
    return None


def commit_curation(dry_run):
    changed = git("status", "--porcelain", "--", *WRITTEN).stdout.strip()
    if not changed:
        return
    branch = git("symbolic-ref", "--short", "HEAD", check=False).stdout.strip()
    if branch != "main":
        print(f"\nNot committed: curation changes wait while the repo is on {branch or 'no branch'}, "
              "not main")
        return
    stat = git("diff", "--shortstat", "--", *WRITTEN).stdout.strip()
    print(f"\n── commit curation ({stat})")
    if dry_run:
        print("   (dry run)")
        return
    message = (f"Curation: daily refresh, {dt.date.today():%Y-%m-%d}\n\n"
               "Wikidata matches and artwork dates, from scripts/refresh.py (new artists and\n"
               "works) and scripts/review.py (reviewed ones). Committed by scripts/publish.py.")
    git("commit", "--quiet", "-m", message, "--only", "--", *WRITTEN)
    # Push only refresh commits: never send on commits of yours that you haven't pushed.
    unpushed = git("log", "--format=%s", "origin/main..HEAD").stdout.splitlines()
    others = [s for s in unpushed if not s.startswith("Curation: daily refresh")]
    if others:
        print(f"   committed; not pushed, as main also has {len(others)} commit(s) of yours "
              "that aren't pushed")
        return
    push = git("push", "--quiet", "origin", "main", check=False)
    print("   pushed" if push.returncode == 0 else
          f"   committed, but the push failed (it'll go with the next one): {push.stderr.strip()}")


def site_fingerprint():
    """What a deploy ships: the code at HEAD and the generated data and Explore files."""
    h = hashlib.sha1(git("rev-parse", "HEAD").stdout.strip().encode())
    for base in (SITE_DATA, FIELDS):
        for f in sorted(p for p in base.rglob("*") if p.is_file()):
            st = f.stat()
            h.update(f"{f.relative_to(ROOT)} {st.st_size} {st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="say what would happen, change nothing")
    ap.add_argument("--rebuild-explore", action="store_true", help="rebuild Explore whatever its age")
    ap.add_argument("--deploy", action="store_true", help="deploy even if nothing has changed")
    args = ap.parse_args()

    why = "asked to" if args.rebuild_explore else explore_status(artwork_keys())
    if why:
        print(f"\nRebuilding Explore: {why}")
        step([VENV_PY, ROOT / "scripts" / "build_fields.py"], args.dry_run)
        step([VENV_PY, ROOT / "scripts" / "build_colourmaps.py"], args.dry_run)

    commit_curation(args.dry_run)

    fingerprint = site_fingerprint()
    last = json.loads(STAMP.read_text()) if STAMP.exists() else {}
    if not args.deploy and last.get("fingerprint") == fingerprint:
        print(f"\nThe hosted site is up to date (deployed {last.get('deployed', '?')}).")
        return
    dirty = git("status", "--porcelain", "--", *CODE).stdout.splitlines()
    if dirty:
        files = ", ".join(line[3:] for line in dirty[:3])
        more = f" and {len(dirty) - 3} more" if len(dirty) > 3 else ""
        print(f"\nNot deployed: uncommitted changes in {files}{more}. Commit them, then run publish.py.")
        return

    step([ROOT / "scripts" / "upload_images.sh"], args.dry_run)
    step([ROOT / "scripts" / "deploy_archive.sh"], args.dry_run)
    if not args.dry_run:
        deployed = dt.datetime.now().isoformat(timespec="minutes")
        STAMP.write_text(json.dumps({"fingerprint": site_fingerprint(), "deployed": deployed}))
        print(f"\nPublished: the hosted site now has {len(artwork_keys())} artworks.")


if __name__ == "__main__":
    main()
