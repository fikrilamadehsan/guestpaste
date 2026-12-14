#!/usr/bin/env python3
"""guestpaste — a tiny guestbook whose database is a pastebin.

Signing the book turns each entry into a paste on freepastebin.com. A
separate "index" paste holds the JSON list of entry paste IDs, so the
guestbook can be rebuilt from the pastebin alone. Because freepastebin
pastes are immutable (the API at https://freepastebin.com/docs has no
update or delete endpoint), every signature creates a fresh index paste;
the newest index ID is remembered in a small local JSON state file.
"""

import argparse
import html
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_URL = "https://freepastebin.com"
STATE_PATH = ".guestpaste.json"
MAX_NAME = 80
MAX_MESSAGE = 2000


class PastebinError(RuntimeError):
    """freepastebin.com is unreachable or unhappy."""


class FreePastebinClient:
    """Small wrapper around the freepastebin.com API.

    Only two calls matter to us: POST /api/pastes to create a paste and
    GET /raw/{id} to read one back as plain text. See
    https://freepastebin.com/docs for the full contract.
    """

    def __init__(self, base_url=BASE_URL, opener=None):
        self.base_url = base_url.rstrip("/")
        self.opener = opener or urllib.request.urlopen

    def _request(self, method, path, body=None, content_type=None):
        headers = {}
        if body is not None:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(
            self.base_url + path, data=body, method=method, headers=headers
        )
        try:
            with self.opener(request, timeout=15) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise PastebinError("freepastebin returned HTTP %d" % exc.code) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise PastebinError("could not reach %s: %s" % (self.base_url, exc)) from exc

    def create_paste(self, content, title=None):
        payload = {"content": content}
        if title:
            payload["title"] = title
        raw = self._request(
            "POST",
            "/api/pastes",
            body=json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )
        try:
            created = json.loads(raw)
        except ValueError as exc:
            raise PastebinError("freepastebin sent something that is not JSON") from exc
        if "id" not in created:
            raise PastebinError("freepastebin did not return a paste id")
        return created

    def get_raw(self, paste_id):
        return self._request("GET", "/raw/%s" % paste_id).decode("utf-8")


class Guestbook:
    """Sign the book; each entry is one paste, listed in an index paste.

    freepastebin pastes can't be edited, so the index is rebuilt (as a
    brand-new paste) every time someone signs. The state file stores the
    current index paste ID plus a mirror of the entry IDs, so the book
    survives even if the index paste ever disappears.
    """

    def __init__(self, client, state_path=STATE_PATH):
        self.client = client
        self.state_path = state_path

    def _load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {"index_paste_id": None, "entry_ids": []}

    def _save_state(self, state):
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")

    def entry_ids(self):
        state = self._load_state()
        index_id = state.get("index_paste_id")
        if index_id:
            try:
                index = json.loads(self.client.get_raw(index_id))
                return [str(paste_id) for paste_id in index["entries"]]
            except (PastebinError, ValueError, KeyError, TypeError):
                # The index paste is unreachable or mangled; the local
                # mirror is our best guess until the next sign.
                pass
        return list(state.get("entry_ids", []))

    def sign(self, name, message):
        entry = {
            "name": name,
            "message": message,
            "signed_at": datetime.now(timezone.utc).isoformat(),
        }
        created = self.client.create_paste(
            json.dumps(entry, ensure_ascii=False), title="guestpaste: %s" % name
        )
        paste_ids = self.entry_ids()
        paste_ids.append(created["id"])
        # Pastes are immutable, so "updating" the index means writing it
        # out again as a new paste and remembering the new ID.
        index = self.client.create_paste(
            json.dumps({"entries": paste_ids}), title="guestpaste index"
        )
        self._save_state(
            {"index_paste_id": index["id"], "entry_ids": paste_ids}
        )
        return entry

    def entries(self):
        found = []
        for paste_id in self.entry_ids():
            try:
                found.append(json.loads(self.client.get_raw(paste_id)))
            except (PastebinError, ValueError):
                # An entry paste that vanished or got mangled: show the
                # rest of the book rather than the error page.
                continue
        return found


def render_entry(entry):
    message = html.escape(entry["message"]).replace("\r\n", "\n").replace("\n", "<br>")
    return (
        '    <li class="entry">\n'
        '      <p class="meta"><strong>%s</strong> '
        '<small>signed %s</small></p>\n'
        '      <p class="message">%s</p>\n'
        "    </li>"
    ) % (html.escape(entry["name"]), html.escape(entry["signed_at"]), message)


def render_page(entries, error=None):
    if entries:
        listing = "\n".join(render_entry(e) for e in reversed(entries))
    else:
        listing = '    <li class="empty">Nobody has signed yet. Be the first.</li>'
    notice = ""
    if error:
        notice = '  <p class="error">%s</p>\n' % html.escape(error)
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>guestpaste</title>
<style>
  body { font-family: Georgia, serif; max-width: 40rem; margin: 2rem auto; padding: 0 1rem; color: #222; }
  h1 a { text-decoration: none; color: inherit; }
  .entry { list-style: none; border-bottom: 1px dashed #bbb; padding: 0.75rem 0; }
  .meta small { color: #777; }
  .message { white-space: pre-wrap; }
  .empty { color: #777; font-style: italic; }
  form td { padding: 0.25rem 0.5rem 0.25rem 0; }
  textarea { width: 100%%; }
  .error { color: #a00; }
  footer { margin-top: 2rem; color: #777; font-size: 0.85rem; }
</style>
</head>
<body>
<h1><a href="/">guestpaste</a></h1>
<p>A guestbook whose database is a <a href="https://freepastebin.com">pastebin</a>.</p>
%(notice)s<ul>
%(listing)s
</ul>
<h2>Sign the book</h2>
<form method="post" action="/sign">
<table>
<tr><td><label for="name">Name</label></td><td><input id="name" name="name" maxlength="80" size="30"></td></tr>
<tr><td><label for="message">Message</label></td><td><textarea id="message" name="message" cols="48" rows="4" maxlength="2000"></textarea></td></tr>
<tr><td></td><td><button type="submit">Sign</button></td></tr>
</table>
</form>
<footer>Every signature becomes a paste. Don't think about it too hard.</footer>
</body>
</html>
""" % {"notice": notice, "listing": listing}


class GuestbookHandler(BaseHTTPRequestHandler):
    guestbook = None

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            self._serve_index()
        else:
            self._respond_html(404, "<h1>404</h1><p>Nothing pasted here.</p>")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path != "/sign":
            self._respond_html(404, "<h1>404</h1><p>Nothing pasted here.</p>")
            return
        form = self._read_form()
        name = (form.get("name", [""])[0] or "").strip()
        message = (form.get("message", [""])[0] or "").strip()
        if not name or not message:
            self._redirect("/?error=empty")
            return
        try:
            # The HTML form enforces these too; this is for everyone else.
            self.guestbook.sign(name[:MAX_NAME], message[:MAX_MESSAGE])
        except PastebinError as exc:
            self._respond_html(502, render_page([], "freepastebin hiccup: %s" % exc))
            return
        self._redirect("/")

    def _serve_index(self):
        try:
            entries = self.guestbook.entries()
            error = None
        except PastebinError as exc:
            entries = []
            error = "could not read the guestbook: %s" % exc
        if not error:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("error"):
                error = "Please fill in both fields before signing."
        self._respond_html(200, render_page(entries, error))

    def _read_form(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        return urllib.parse.parse_qs(raw)

    def _respond_html(self, code, body):
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()


def build_server(host, port, guestbook):
    handler = type("BoundGuestbookHandler", (GuestbookHandler,), {"guestbook": guestbook})
    return ThreadingHTTPServer((host, port), handler)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="a guestbook whose database is a pastebin"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--state", default=STATE_PATH)
    args = parser.parse_args(argv)
    guestbook = Guestbook(FreePastebinClient(), args.state)
    server = build_server(args.host, args.port, guestbook)
    print("guestpaste listening on http://%s:%d (state: %s)" % (
        args.host, args.port, args.state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
