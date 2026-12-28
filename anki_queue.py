#!/usr/bin/env python3
"""Print the exact cards Anki will serve for a deck today, as JSON {new, due}.

New cards may be drawn at random each day, so this asks Anki's own scheduler - on a
temporary copy of the collection, never the live file.

    VENV="$HOME/Library/Application Support/anki-radio/venv"
    "$VENV/bin/python" anki_queue.py English [--tomorrow]

Needs the `anki` package, same version as the app:
    uv venv --python 3.12 "$VENV" && uv pip install --python "$VENV/bin/python" anki==26.9.5
"""
import json, os, shutil, sqlite3, sys, tempfile

COL = os.path.expanduser("~/Library/Application Support/Anki2/User 1/collection.anki2")


def main():
    deck, tomorrow = sys.argv[1], "--tomorrow" in sys.argv
    from anki.collection import Collection
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "collection.anki2")
        for ext in ("", "-wal"):
            if os.path.exists(COL + ext):
                shutil.copy2(COL + ext, copy + ext)
        db = sqlite3.connect(copy)
        if tomorrow:                    # an older collection is one day further along
            db.execute("update col set crt = crt - 86400")
            db.commit()
        db.close()
        col = Collection(copy)
        try:
            if col.db.scalar("pragma quick_check") != "ok":
                sys.exit("copy was taken mid-write; try again")
            col.decks.select(col.decks.id_for_name(deck))
            q = col.sched.get_queued_cards(fetch_limit=9999)
            out = {"new": [], "due": []}
            for c in q.cards:
                out["new" if c.queue == 0 else "due"].append(c.card.id)
        finally:
            col.close()
    print(json.dumps(out))


if __name__ == "__main__":
    main()
