"""Tests for guestpaste.

The pastebin is faked in-process; nothing here talks to the real
freepastebin.com. Run from the repo root:

    python3 -m unittest discover -s tests
"""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakePastebin:
    """In-memory stand-in for freepastebin.com.

    Mimics the two behaviours guestpaste relies on: POST /api/pastes
    returns a JSON document with an "id", and GET /raw/{id} returns the
    exact text that was stored. Like the real thing, pastes are
    immutable and can only grow in number.
    """

    def __init__(self):
        self.pastes = {}
        self.counter = 0
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url
        method = request.get_method()
        if method == "POST" and url.endswith("/api/pastes"):
            payload = json.loads(request.data.decode("utf-8"))
            self.counter += 1
            paste_id = "paste%d" % self.counter
            self.pastes[paste_id] = payload["content"]
            return FakeResponse(
                json.dumps(
                    {
                        "id": paste_id,
                        "url": "https://freepastebin.com/%s" % paste_id,
                        "raw_url": "https://freepastebin.com/raw/%s" % paste_id,
                    }
                ).encode("utf-8")
            )
        if method == "GET" and "/raw/" in url:
            paste_id = url.rsplit("/", 1)[-1]
            content = self.pastes.get(paste_id)
            if content is None:
                raise urllib.error.HTTPError(
                    url, 404, "no such paste", {}, io.BytesIO(b"")
                )
            return FakeResponse(content.encode("utf-8"))
        raise AssertionError("unexpected request: %s %s" % (method, url))


class GuestbookTest(unittest.TestCase):
    def setUp(self):
        self.pastebin = FakePastebin()
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self.tmp.name, "state.json")
        self.book = app.Guestbook(
            app.FreePastebinClient(opener=self.pastebin), self.state_path
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _write_state(self, state):
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)

    def test_sign_stores_entry_as_its_own_paste(self):
        self.book.sign("Amara", "hello from the pastebin side")
        paste_id = self.book.entry_ids()[0]
        stored = json.loads(self.pastebin.pastes[paste_id])
        self.assertEqual(stored["name"], "Amara")
        self.assertEqual(stored["message"], "hello from the pastebin side")
        self.assertIn("signed_at", stored)

    def test_each_sign_recreates_the_index_paste(self):
        self.book.sign("Amara", "one")
        first_index = self.book._load_state()["index_paste_id"]
        self.book.sign("Bram", "two")
        state = self.book._load_state()
        self.assertNotEqual(state["index_paste_id"], first_index)
        index = json.loads(self.pastebin.pastes[state["index_paste_id"]])
        self.assertEqual(len(index["entries"]), 2)

    def test_index_paste_alone_is_enough_to_rebuild_the_book(self):
        self.book.sign("Amara", "one")
        self.book.sign("Bram", "two")
        state = self.book._load_state()
        # Wipe the local mirror; the index paste still knows everything.
        self._write_state(
            {"index_paste_id": state["index_paste_id"], "entry_ids": []}
        )
        self.assertEqual(len(self.book.entry_ids()), 2)

    def test_missing_index_falls_back_to_the_local_mirror(self):
        self.book.sign("Amara", "one")
        state = self.book._load_state()
        del self.pastebin.pastes[state["index_paste_id"]]
        self.assertEqual(self.book.entry_ids(), state["entry_ids"])

    def test_entries_skips_pastes_that_are_gone_or_mangled(self):
        self.book.sign("Amara", "one")
        self.book.sign("Bram", "two")
        first, second = self.book.entry_ids()
        del self.pastebin.pastes[first]
        self.pastebin.pastes[second] = "this is not json {{{"
        self.assertEqual(self.book.entries(), [])

    def test_entries_fetches_raw_content_for_every_id(self):
        self.book.sign("Amara", "one")
        self.book.sign("Bram", "two")
        names = sorted(e["name"] for e in self.book.entries())
        self.assertEqual(names, ["Amara", "Bram"])


class RenderTest(unittest.TestCase):
    def test_escapes_user_content(self):
        page = app.render_page(
            [
                {
                    "name": "<b>eve</b>",
                    "message": "<script>alert(1)</script>",
                    "signed_at": "2026-10-01T12:00:00+00:00",
                }
            ]
        )
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("&lt;b&gt;eve&lt;/b&gt;", page)

    def test_newest_entry_first(self):
        page = app.render_page(
            [
                {"name": "first", "message": "a", "signed_at": "t1"},
                {"name": "second", "message": "b", "signed_at": "t2"},
            ]
        )
        self.assertLess(page.index("second"), page.index("first"))

    def test_empty_book_message(self):
        self.assertIn("Nobody has signed yet", app.render_page([]))

    def test_error_notice_is_escaped(self):
        page = app.render_page([], error="<script>")
        self.assertIn("&lt;script&gt;", page)


class ClientTest(unittest.TestCase):
    def test_create_paste_posts_json(self):
        pastebin = FakePastebin()
        client = app.FreePastebinClient(opener=pastebin)
        created = client.create_paste("hello", title="guestpaste: test")
        self.assertIn(created["id"], pastebin.pastes)
        request = pastebin.requests[-1]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.headers.get("Content-type"), "application/json"
        )
        self.assertEqual(pastebin.pastes[created["id"]], "hello")

    def test_http_error_becomes_pastebin_error(self):
        def opener(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 500, "boom", {}, io.BytesIO(b"")
            )

        client = app.FreePastebinClient(opener=opener)
        with self.assertRaises(app.PastebinError):
            client.create_paste("hello")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keeps 303 responses visible to the test instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HandlerTest(unittest.TestCase):
    """End-to-end through the real http.server handler, fake pastebin."""

    def setUp(self):
        self.pastebin = FakePastebin()
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self.tmp.name, "state.json")
        book = app.Guestbook(
            app.FreePastebinClient(opener=self.pastebin), self.state_path
        )
        self.server = app.build_server("127.0.0.1", 0, book)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_get_index_shows_form_and_title(self):
        with urllib.request.urlopen(self.base + "/") as response:
            body = response.read().decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertIn("Sign the book", body)
        self.assertIn("Nobody has signed yet", body)

    def test_post_sign_creates_pastes_and_redirects(self):
        opener = urllib.request.build_opener(NoRedirect)
        data = urllib.parse.urlencode({"name": "Ada", "message": "hi"}).encode()
        request = urllib.request.Request(self.base + "/sign", data=data, method="POST")
        try:
            opener.open(request)
            self.fail("expected a redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 303)
            self.assertEqual(exc.headers["Location"], "/")
        # One paste for the entry, one for the recreated index.
        self.assertEqual(len(self.pastebin.pastes), 2)
        with urllib.request.urlopen(self.base + "/") as response:
            body = response.read().decode("utf-8")
        self.assertIn("Ada", body)
        self.assertIn("hi", body)

    def test_post_sign_without_message_makes_no_pastes(self):
        opener = urllib.request.build_opener(NoRedirect)
        data = urllib.parse.urlencode({"name": "Ada", "message": ""}).encode()
        request = urllib.request.Request(self.base + "/sign", data=data, method="POST")
        try:
            opener.open(request)
            self.fail("expected a redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 303)
            self.assertEqual(exc.headers["Location"], "/?error=empty")
        self.assertEqual(self.pastebin.pastes, {})

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/nope")
        self.assertEqual(ctx.exception.code, 404)

    def test_post_sign_truncates_oversized_fields(self):
        opener = urllib.request.build_opener(NoRedirect)
        data = urllib.parse.urlencode(
            {"name": "n" * 300, "message": "m" * 5000}
        ).encode()
        request = urllib.request.Request(self.base + "/sign", data=data, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(request)
        self.assertEqual(ctx.exception.code, 303)
        with open(self.state_path, encoding="utf-8") as fh:
            state = json.load(fh)
        index = json.loads(self.pastebin.pastes[state["index_paste_id"]])
        entry = json.loads(self.pastebin.pastes[index["entries"][0]])
        self.assertEqual(entry["name"], "n" * app.MAX_NAME)
        self.assertEqual(entry["message"], "m" * app.MAX_MESSAGE)


if __name__ == "__main__":
    unittest.main()
