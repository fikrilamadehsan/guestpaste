# guestpaste

A guestbook whose database is a pastebin.

You sign the book, and your message is POSTed to
[freepastebin.com](https://freepastebin.com) — a free, no-signup paste
service with a tiny public API — as its very own paste. Don't do this in
production, but it works.

## Why?

I wanted durable storage for a toy project with zero setup: no database, no
migrations, no account. A pastebin gives you exactly that, forever, for free.
The trade-offs are so obviously bad that they wrap back around to being
delightful (see [Limitations](#limitations)).

## How it works

```
browser ──POST /sign──▶ guestpaste ──POST /api/pastes──▶ freepastebin.com
                        │   1. entry paste   {"name": ..., "message": ..., "signed_at": ...}
                        │   2. new index paste {"entries": [id, id, ...]}
                        │
browser ──GET /────▶ guestpaste ──GET /raw/{index_id}──▶ freepastebin.com
                        └──GET /raw/{entry_id}──▶ each entry, newest first
```

- **Entries** are stored one paste per signature, as a small JSON document
  (`name`, `message`, `signed_at`). Read back via `GET /raw/{id}`.
- **The index** is another paste holding the JSON list of entry paste IDs.
  freepastebin pastes are *immutable* — the API has no update or delete
  endpoint — so "appending" to the index actually creates a brand-new index
  paste containing the full list every time someone signs. The newest index
  ID is written to a local state file (`.guestpaste.json`), which also keeps
  a mirror of the entry IDs in case the index paste ever vanishes.
- Rendering the home page fetches the index paste, then every entry paste, and
  shows them newest first.

Stdlib only (`http.server`, `urllib`). One file, plus tests.

## Running it

```sh
python3 app.py            # http://127.0.0.1:8000
python3 app.py --port 8080 --state /tmp/guestpaste.json
```

The state file appears next to `app.py` on first sign. Delete it and you
lose the pointer to the index paste — which is the one truly local piece of
state. (The book itself is still out there, made entirely of pastes.)

## Tests

```sh
python3 -m unittest discover -s tests
```

Nothing in the test suite talks to the real service; a small in-memory fake
plays the part of freepastebin.com.

## Limitations

This is a toy, and every design decision shows it:

- **Everything is public and indexable.** That is, after all, what a
  pastebin is. Every guestbook entry is a paste anyone can read, and so is
  the index that lists them. If you want privacy, you have come to the
  wrong repository.
- **No auth, no moderation.** Anyone who finds the page can sign it, with
  anything. A determined vandal can also just… look at the index paste and
  sign twelve thousand times. The server truncates names to 80 characters
  and messages to 2,000 and that is the entire security model.
- **Consistency is, at best, eventual.** The service doesn't promise
  read-your-writes; if anything between you and it caches responses, a fresh
  signature might take a moment to show up on the page. Treat reads as
  best-effort.
- **Signatures are O(n) reads and two writes.** Every page view fetches the
  index plus one paste per entry; every signature creates two new pastes
  (the entry and the rewritten index). The pastebin grows monotonically with
  your guestbook's popularity.
- **The service logs everything.** Every request to freepastebin.com —
  including full paste contents, IPs and fingerprints — is recorded and kept
  indefinitely; see their [data notice](https://freepastebin.com/data-notice).
  Signing this guestbook is a public act in every sense.

## License

[MIT](LICENSE) © Fajar Saputra
