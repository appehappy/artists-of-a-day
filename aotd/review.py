"""The review queues behind scripts/review.py: what's waiting, and saving decisions.

Two queues, both rows with status needs_review in files the pipeline reads:

  match  curation/wikidata_matches.csv  is this Wikidata entry the artist?
  date   curation/artwork_years.csv     was this work made then? Copies of one work in
                                        a post (same title, year and source) are one item.

A decision sets the row to 'confirmed' or 'wrong', which the pipeline never overwrites.
Every save re-reads the file and changes only the decided rows, so it can't undo what a
refresh wrote in the meantime.
"""
import csv
import json
import os
import re
from collections import defaultdict

from aotd import dates, enrich
from aotd import wikidata as wd
from aotd.config import CURATION_DIR, RAW_DIR
from aotd.manifest import MANIFEST, load_downloads, thumb_path

MATCHES = CURATION_DIR / "wikidata_matches.csv"
YEARS = dates.ARTWORK_YEARS
WAITING = "needs_review"
QID = re.compile(r"\bQ[1-9]\d*\b")
WORKS_SHOWN = 12
CANDIDATES_SHOWN = 6


class ReviewError(Exception):
    """A decision that can't be saved; the message is shown to the reviewer."""


# --- the CSV files ----------------------------------------------------------------------

def read(path):
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        return list(reader), reader.fieldnames


def write(path, rows, fields):
    """Same format as the pipeline's own writes, so diffs show only what was decided."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def match_id(row):
    return f"match/{row['slug']}"


def date_id(row):
    return "date/" + json.dumps([row[k] for k in ("post_id", "source", "title", "year")],
                                ensure_ascii=False)


# --- what the reviewer sees ---------------------------------------------------------------

def jsonl_cache(path):
    if not path.exists():
        return {}
    with open(path) as f:
        return dict(json.loads(line) for line in f if line.strip())


class Archive:
    """What the archive knows about each artist and work, for judging a row."""

    def __init__(self, db):
        self.db = db
        self.merged = enrich.load_overrides()["artist_merge"]
        self.files = load_downloads() if MANIFEST.exists() else {}
        cache = RAW_DIR / "wikidata"
        self.exact, self.searches, self.people, self.refs = (
            jsonl_cache(cache / f"{n}.jsonl") for n in ("exact", "search", "people", "refs"))

    def artist(self, slug):
        r = self.db.execute("SELECT id, name, birth_year, death_year, nationality, roles FROM artists "
                            "WHERE slug = ?", (self.merged.get(slug, slug),)).fetchone()
        if not r:
            return None
        posts = self.db.execute(
            "SELECT p.id, p.url, p.descriptor, coalesce(p.feature_date, substr(p.published, 1, 10)) "
            "FROM posts p JOIN post_artists pa ON pa.post_id = p.id WHERE pa.artist_id = ? ORDER BY 4",
            (r[0],)).fetchall()
        return {"name": r[1], "birth": r[2], "death": r[3], "nationality": r[4],
                "roles": json.loads(r[5]), "descriptor": posts[0][2] if posts else None,
                "posts": [{"id": p[0], "url": p[1], "date": p[3]} for p in posts]}

    def works(self, post_ids, limit=WORKS_SHOWN):
        """Up to `limit` artworks spread evenly through the posts."""
        marks = ",".join("?" * len(post_ids))
        rows = self.db.execute(
            f"SELECT post_id, url_hash, title, year_start FROM images WHERE kind = 'artwork' "
            f"AND post_id IN ({marks}) ORDER BY post_id, position", post_ids).fetchall()
        step = max(1, len(rows) / limit)
        picked = [rows[int(i * step)] for i in range(min(limit, len(rows)))]
        return [{"image": f"{p}/{h}", "title": t, "year": y} for p, h, t, y in picked]

    def post(self, post_id):
        r = self.db.execute("SELECT url, coalesce(feature_date, substr(published, 1, 10)), "
                            "max(substr(published, 1, 4), coalesce(substr(feature_date, 1, 4), '')) "
                            "FROM posts WHERE id = ?", (post_id,)).fetchone()
        return {"url": r[0], "date": r[1], "ceiling": int(r[2])} if r and r[0] else None

    def dated_beside(self, post_id):
        """Years of the post's works that a caption, filename or person dates. (The + keeps
        SQLite to the index on posts: the one on kind is 300 times slower here.)"""
        return [y for (y,) in self.db.execute(
            "SELECT DISTINCT year_start FROM images WHERE post_id = ? AND +kind = 'artwork' AND "
            "year_source IN ('caption', 'filename', 'manual') ORDER BY 1", (post_id,))]

    def candidates(self, row, artist):
        """The proposed person, then the others Wikidata offered when it was matched."""
        found = {}
        who = {"name": row["name"], "birth": artist and artist["birth"],
               "nationality": artist and artist["nationality"]}
        for name in wd.search_names(row["name"]):
            for rank, q in enumerate(dict.fromkeys(self.exact.get(name, []) + self.searches.get(name, []))):
                if q in self.people and q not in found:
                    d = wd.describe(self.people[q], self.refs)
                    if d["human"]:
                        found[q] = {**person(d), "score": wd.score(who, d, rank)[0]}
        first = found.pop(row["qid"], None) or {
            "qid": row["qid"], "label": row["wikidata_label"], "description": row["description"],
            "birth": int(row["wikidata_birth"]) if row["wikidata_birth"] else None}
        return ([first] + sorted(found.values(), key=lambda c: -c["score"]))[:CANDIDATES_SHOWN]

    def image(self, post_id, url_hash):
        """(local file or None, blog URL or None) for an image's thumbnail."""
        rec = self.files.get((post_id, url_hash))
        path = thumb_path(rec["path"]) if rec else None
        r = self.db.execute("SELECT original_url, src_url FROM images WHERE post_id = ? AND url_hash = ?",
                            (post_id, url_hash)).fetchone()
        url = (r[0] or r[1]) if r else None
        return path if path and path.exists() else None, url if url and url.startswith("http") else None


def person(d):
    return {k: d[k] for k in ("qid", "label", "description", "birth", "death", "countries",
                              "occupations", "enwiki")} | {
        "birthplace": d["birthplace"]["name"] if d["birthplace"] else None}


def match_items(archive):
    """Likeliest matches first: they go fastest."""
    rows = [r for r in read(MATCHES)[0] if r["status"] == WAITING]
    items = []
    for r in sorted(rows, key=lambda r: (-float(r["score"] or 0), r["slug"])):
        artist = archive.artist(r["slug"])
        items.append({
            "id": match_id(r), "kind": "match", "name": r["name"], "artist": artist,
            "reasons": r["reasons"].split("; ") if r["reasons"] else [],
            "works": archive.works([p["id"] for p in artist["posts"]]) if artist else [],
            "candidates": archive.candidates(r, artist)})
    return items


def date_items(archive):
    """In artist order, so works that share a source page come together."""
    groups = defaultdict(list)
    for r in read(YEARS)[0]:
        if r["status"] == WAITING:
            groups[date_id(r)].append(r)
    items = []
    for key, rows in groups.items():
        r = rows[0]
        confidence, _, note = r["note"].partition(": ")
        if confidence not in ("high", "medium", "low"):
            confidence, note = None, r["note"]
        disagree = re.search(r"disagree: (.+)", r["note"]) if r["source"] == "wikidata" else None
        items.append({
            "id": key, "kind": "date", "title": r["title"], "year": r["year"], "source": r["source"],
            "artist": archive.artist(r["artist"]) or {"name": r["artist"]},
            "images": [f"{x['post_id']}/{x['url_hash']}" for x in rows],
            "confidence": confidence, "note": note,
            "links": [u for u in r["evidence"].split() if re.match(r"https?://", u)],
            "qids": QID.findall(r["evidence"]) if r["source"] == "wikidata" else [],
            "options": disagree.group(1).split(", ") if disagree else [],
            "post": archive.post(r["post_id"]), "beside": archive.dated_beside(r["post_id"])})
    return items


# --- saving -------------------------------------------------------------------------------

def decide(archive, item_id, status, value=None, details=None):
    """Record a decision. For a match, value is the right person's QID, with what's known
    of them in details; for a date, the year as text. Returns what undo() needs."""
    if status not in dates.MANUAL:
        raise ReviewError(f"Unknown decision: {status}")
    is_match = item_id.startswith("match/")
    path, row_id = (MATCHES, match_id) if is_match else (YEARS, date_id)
    rows, fields = read(path)
    picked = [i for i, r in enumerate(rows) if r["status"] == WAITING and row_id(r) == item_id]
    if not picked:
        raise ReviewError("This row isn't waiting for review any more. Reload the page.")
    before = [dict(rows[i]) for i in picked]
    for i in picked:
        rows[i]["status"] = status
        if status == "confirmed":
            rows[i].update(match_change(rows[i], value, details or {}) if is_match
                           else date_change(rows[i], value, archive))
    write(path, rows, fields)
    return {"id": item_id, "path": path, "before": before, "after": [dict(rows[i]) for i in picked]}


def match_change(row, value, details):
    m = QID.fullmatch((value or "").strip())
    if not m:
        raise ReviewError("That isn't a Wikidata ID, such as Q5582.")
    if m.group() == row["qid"]:
        return {}
    text = lambda k: " ".join(str(details.get(k) or "").split())  # noqa: E731
    return {"qid": m.group(), "wikidata_label": text("label"), "description": text("description"),
            "wikidata_birth": text("birth"), "score": "", "reasons": "chosen in review"}


def date_change(row, value, archive):
    text = " ".join((value or "").split())
    year = dates.parse_year(text)
    if not year:
        raise ReviewError("Type a year: 1965, c.1965, 1960-65 or 1950s.")
    post = archive.post(row["post_id"])
    if post and max(year[0], year[1] or year[0]) > post["ceiling"]:
        raise ReviewError(f"The post is from {post['ceiling']}, so the work can't be later than that.")
    return {"year": text}


def undo(done):
    """Put back the rows a decision changed, unless they've changed again since."""
    rows, fields = read(done["path"])
    places = []
    for after in done["after"]:
        if after not in rows:
            raise ReviewError("The row has changed since, so there's nothing to undo.")
        places.append(rows.index(after))
    for i, before in zip(places, done["before"]):
        rows[i] = before
    write(done["path"], rows, fields)


def counts():
    """{kind: {waiting, reviewed}} in items, from the files."""
    out = {}
    for kind, path, row_id in (("match", MATCHES, match_id), ("date", YEARS, date_id)):
        rows = read(path)[0]
        ids = lambda want: len({row_id(r) for r in rows if r["status"] in want})  # noqa: E731
        out[kind] = {"waiting": ids({WAITING}), "reviewed": ids(dates.MANUAL)}
    return out
