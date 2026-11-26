"""Merge Phase 3 enrichment and manual curation into a freshly built database.

Inputs (all optional, so a build works before enrichment has run):
  curation/overrides.json        manual fixes, applied last
  derived/image_kinds.jsonl      CLIP re-classifications (artwork -> portrait)
  derived/colors.jsonl           palettes per image
  derived/similar.jsonl          nearest artworks per image
  derived/wikidata_artists.json  facts for matched artists, keyed by slug
  curation/artwork_years.csv     artwork dates from Wikidata and research (aotd/dates.py)
  derived/artwork_media.jsonl    medium per artwork from CLIP (scripts/classify_media.py)
  curation/media_sample.csv      hand-labelled media (also the classifier's test set)
"""
import csv
import json
from collections import Counter

from aotd import dates
from aotd.config import CURATION_DIR, DERIVED_DIR
from aotd.wikidata import fold

OVERRIDES = CURATION_DIR / "overrides.json"
MEDIA_SAMPLE = CURATION_DIR / "media_sample.csv"


def load_overrides():
    """{post_kind: {post_id: kind}, post_subject: {post_id: name},
    image_kind: {"post_id/url_hash": kind}, artist_merge: {slug: canonical slug},
    image_year: {"post_id/url_hash": "c.1965"}, image_medium: {"post_id/url_hash": "print"},
    image_maker: {"post_id/url_hash" or "post_id": artist slug, a name, or "" for none},
    maker_alias: {name as credited: artist slug or the name to show}}"""
    o = json.loads(OVERRIDES.read_text()) if OVERRIDES.exists() else {}
    return {k: {kk: vv for kk, vv in o.get(k, {}).items() if not kk.startswith("_")}
            for k in ("post_kind", "post_subject", "image_kind", "artist_merge", "image_year",
                      "image_medium", "image_maker", "maker_alias")}


def jsonl(path):
    if not path.exists():
        return []
    with open(path) as f:
        return [r for r in map(json.loads, f) if "error" not in r]


def merge(db, overrides):
    """Apply enrichment to the open database. Returns counts for reporting."""
    stats = Counter()

    for r in jsonl(DERIVED_DIR / "image_kinds.jsonl"):
        cur = db.execute("UPDATE images SET kind = ?, kind_source = 'clip' "
                         "WHERE post_id = ? AND url_hash = ? AND kind = 'artwork'",
                         (r["kind"], r["post_id"], r["url_hash"]))
        stats["clip kind changes"] += cur.rowcount
    for key, kind in overrides["image_kind"].items():
        post_id, url_hash = key.split("/")
        cur = db.execute("UPDATE images SET kind = ?, kind_source = 'manual' "
                         "WHERE post_id = ? AND url_hash = ?", (kind, post_id, url_hash))
        stats["manual kind changes"] += cur.rowcount

    rows = [(r["post_id"], r["url_hash"], json.dumps(r["palette"]), json.dumps(r["buckets"]),
             r["hue"], r["lightness"]) for r in jsonl(DERIVED_DIR / "colors.jsonl")]
    db.executemany("INSERT OR REPLACE INTO image_colors VALUES (?, ?, ?, ?, ?, ?)", rows)
    stats["images with colours"] = len(rows)

    rows = [(r["post_id"], r["url_hash"], json.dumps(r["similar"]))
            for r in jsonl(DERIVED_DIR / "similar.jsonl")]
    db.executemany("INSERT OR REPLACE INTO image_similar VALUES (?, ?, ?)", rows)
    stats["images with similar works"] = len(rows)

    facts_path = DERIVED_DIR / "wikidata_artists.json"
    facts = json.loads(facts_path.read_text()) if facts_path.exists() else {}
    ids = dict(db.execute("SELECT slug, id FROM artists"))
    demonym_region = Counter()
    for slug, f in facts.items():
        slug = overrides["artist_merge"].get(slug, slug)
        if slug not in ids:
            continue
        db.execute("INSERT OR REPLACE INTO artist_wikidata VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            ids[slug], f["qid"], f["label"], f["description"], f["birth"], f["death"], f["gender"],
            json.dumps(f["countries"]), json.dumps(f["birthplace"]) if f["birthplace"] else None,
            json.dumps(f["movements"]), json.dumps(f["occupations"]), f["enwiki"]))
        # Wikidata's dates replace parsed ones only when it has a birth year: some
        # entries know just a death year, and mixing sources gives nonsense ranges.
        if f["birth"]:
            db.execute("UPDATE artists SET birth_year = ?, death_year = ?, dates_source = 'wikidata' "
                       "WHERE id = ?", (f["birth"], f["death"], ids[slug]))
        db.execute("UPDATE artists SET wikidata_qid = ?, region = ? WHERE id = ?",
                   (f["qid"], f["region"], ids[slug]))
        stats["artists matched to Wikidata"] += 1
        for d in f["demonyms"]:
            if f["region"] and fold(d):
                demonym_region[(" ".join(fold(d)), f["region"])] += 1
    db.execute("UPDATE artists SET dates_source = 'parsed' "
               "WHERE dates_source IS NULL AND birth_year IS NOT NULL")

    # Unmatched artists: infer region from the nationality as written ("Polish-born
    # French" -> the last demonym that Wikidata matches taught us a region for).
    best = {}
    for (demonym, region), n in demonym_region.items():
        if n > best.get(demonym, (None, 0))[1]:
            best[demonym] = (region, n)
    for aid, nat in db.execute("SELECT id, nationality FROM artists "
                               "WHERE region IS NULL AND nationality IS NOT NULL").fetchall():
        region = region_from_nationality(nat, {d: r for d, (r, _) in best.items()})
        if region:
            db.execute("UPDATE artists SET region = ? WHERE id = ?", (region, aid))
            stats["regions from nationality"] += 1

    stats.update(apply_media(db, overrides))   # before dates: a photograph can't predate 1826
    stats.update(dates.apply(db, overrides))
    return stats


def apply_media(db, overrides):
    """Medium per artwork: CLIP's, then hand labels (the test sample, then overrides)."""
    stats = Counter()
    rows = [(r["medium"], r["p"], r["post_id"], r["url_hash"])
            for r in jsonl(DERIVED_DIR / "artwork_media.jsonl")]
    db.executemany("UPDATE images SET medium = ?, medium_p = ?, medium_source = 'clip' "
                   "WHERE post_id = ? AND url_hash = ?", rows)
    stats["artworks with a medium"] = len(rows)
    manual = {}
    if MEDIA_SAMPLE.exists():
        with open(MEDIA_SAMPLE) as f:
            manual = {f'{r["post_id"]}/{r["url_hash"]}': r["medium"] for r in csv.DictReader(f) if r["medium"]}
    manual.update(overrides["image_medium"])
    for key, medium in manual.items():
        post_id, url_hash = key.split("/")
        cur = db.execute("UPDATE images SET medium = ?, medium_p = NULL, medium_source = 'manual' "
                         "WHERE post_id = ? AND url_hash = ?", (medium, post_id, url_hash))
        stats["manual media"] += cur.rowcount
    return stats


def region_from_nationality(nationality, demonym_region):
    """The region of the last demonym in the text: 'Polish-born French' -> French's."""
    text = f" {' '.join(fold(nationality))} "
    best_end, region = -1, None
    for demonym, r in demonym_region.items():
        i = text.rfind(f" {demonym} ")
        if i >= 0 and i + len(demonym) > best_end:
            best_end, region = i + len(demonym), r
    return region
