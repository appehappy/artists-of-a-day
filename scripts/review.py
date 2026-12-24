"""Review uncertain Wikidata matches and artwork dates in the browser, by keyboard.

Opens a page served from this computer only. Each decision is saved at once to
curation/wikidata_matches.csv or curation/artwork_years.csv (aotd/review.py), so you can
stop at any point and carry on later. The next daily refresh puts them on the site; to do
it now, run refresh.py and then publish.py.

The page looks people and works up on Wikidata as you go, for their pictures and facts.

Usage: python3 scripts/review.py [--port 4322] [--no-open]
"""
import argparse
import json
import re
import sqlite3
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from aotd import review  # noqa: E402
from aotd.config import DB_PATH  # noqa: E402

PAGE = Path(__file__).resolve().parent / "review.html"


class Handler(BaseHTTPRequestHandler):
    archive = None
    lock = threading.Lock()   # one request at a time touches the database and the files
    done = []                 # this session's decisions, for undo

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:   # the page was closed or reloaded mid-reply
            pass

    def reply(self, body, content_type="application/json", status=200, cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Refuse other websites: they could otherwise post decisions to this address."""
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (
                origin is None or origin in {f"http://{h}" for h in hosts}):
            return True
        self.reply({"error": "Only this computer's review page can use this."}, status=403)
        return False

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/":
            self.reply(PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/queue":
            with self.lock:
                self.reply({"match": review.match_items(self.archive),
                            "date": review.date_items(self.archive),
                            "counts": review.counts(), "undo": len(self.done)})
        elif self.path.startswith(("/thumb/", "/full/")) and self.path.count("/") == 3:
            _, size, post_id, url_hash = self.path.split("/")
            with self.lock:
                path, url = self.archive.image(post_id, url_hash)
            if path and size == "thumb":
                self.reply(path.read_bytes(), "image/webp", cache="max-age=86400")
            elif url:   # not downloaded on this computer, or full size: from the blog
                self.send_response(302)
                self.send_header("Location", re.sub(r"(/|=)s0(?=/|$)", r"\1s640", url) if size == "thumb" else url)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.reply({"error": "No such image."}, status=404)
        else:
            self.reply({"error": "Not found."}, status=404)

    def do_POST(self):
        if not self.local():
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            with self.lock:
                if self.path == "/api/decide":
                    self.done.append(review.decide(self.archive, body["id"], body["status"],
                                                   body.get("value"), body.get("details")))
                    item = body["id"]
                elif self.path == "/api/undo":
                    if not self.done:
                        raise review.ReviewError("Nothing to undo.")
                    last = self.done.pop()
                    review.undo(last)
                    item = last["id"]
                else:
                    return self.reply({"error": "Not found."}, status=404)
                self.reply({"id": item, "counts": review.counts(), "undo": len(self.done)})
        except review.ReviewError as e:
            self.reply({"error": str(e)}, status=409)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self.reply({"error": f"Bad request: {e}"}, status=400)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=4322)
    ap.add_argument("--no-open", action="store_true", help="don't open the browser")
    args = ap.parse_args()
    if not DB_PATH.exists():
        sys.exit("No database yet: run fetch_feed.py and build_db.py once first (see README).")

    # Read into memory, so a refresh can rebuild the file while this is open.
    db = sqlite3.connect(":memory:", check_same_thread=False)
    with sqlite3.connect(DB_PATH) as disk:
        disk.backup(db)
    disk.close()
    Handler.archive = review.Archive(db)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        sys.exit(f"Can't use port {args.port} ({e.strerror}). Already open? Else try --port.")
    url = f"http://127.0.0.1:{args.port}/"
    waiting = {k: c["waiting"] for k, c in review.counts().items()}
    print(f"{waiting['match']} Wikidata matches and {waiting['date']} artwork dates to review\n"
          f"{url}   (Ctrl-C to stop; decisions are saved as you make them)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        left = {k: c["waiting"] for k, c in review.counts().items()}
        print(f"\n{sum(waiting.values()) - sum(left.values())} reviewed this time; "
              f"{left['match']} matches and {left['date']} dates left.")


if __name__ == "__main__":
    main()
