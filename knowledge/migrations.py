"""Idempotent upgrades of the shared search corpus and the demo records."""
import json
from collections import defaultdict, deque

from knowledge.documents import clauses
from knowledge.store import invalidate, key
from neural.api import infer


def repair_tables(db):
    for doc in db.rows("SELECT id,name FROM docs"):
        if not doc["name"].lower().endswith(".docx"):
            continue
        raw = db.one("SELECT data FROM docs WHERE id=?", (doc["id"],))["data"]
        parsed = clauses(doc["name"], bytes(raw))
        old = db.rows("SELECT id,ref,quote,heading FROM parts WHERE doc=? ORDER BY ordinal", (doc["id"],))
        fields = ("ref", "quote", "heading")
        if [[p[k] for k in fields] for p in parsed] == [[p[k] for k in fields] for p in old]:
            continue
        # Retain the IDs of unchanged quotations, including specialist tags and FAQ links.
        by_text = defaultdict(deque)
        for p in old:
            by_text[(p["ref"], p["quote"])].append(p)
        changes = []
        for ordinal, p in enumerate(parsed, 1):
            matches = by_text[(p["ref"], p["quote"])]
            if matches:
                prev = matches.popleft()
                if prev["heading"] != p["heading"]:
                    changes.append((ordinal, p, prev["id"]))
                db.run("UPDATE parts SET ordinal=?,heading=? WHERE id=?", (ordinal, p["heading"], prev["id"]))
            else:
                changes.append((ordinal, p, None))
        if changes:
            annotated = infer("annotate", [p for _, p, _ in changes])
            for (ordinal, _, existing), p in zip(changes, annotated["parts"], strict=True):
                vector = json.dumps(p["vector"])
                if existing:
                    db.run("UPDATE parts SET vector=? WHERE id=?", (vector, existing))
                else:
                    db.run("INSERT INTO parts VALUES (?,?,?,?,?,?,?,?)", (key(), doc["id"], ordinal,
                           p["ref"], p["heading"], p["quote"], p["tags"], vector))
        for remaining in by_text.values():
            for prev in remaining:
                db.run("DELETE FROM parts WHERE id=?", (prev["id"],))
        db.run("UPDATE docs SET status=? WHERE id=?", ("indexed" if parsed else "needs_ocr", doc["id"]))
        invalidate(db)


def clean_demo(db):
    # Only a standalone junk value identifies a disposable question or answer.
    junk = {"хуй"}
    for t in db.rows("SELECT id,question,answer FROM faq"):
        if any((t[k] or "").strip().casefold() in junk for k in ("question", "answer")):
            db.run("DELETE FROM faq WHERE id=?", (t["id"],))
    for t in db.rows("SELECT id,question FROM tickets"):
        if t["question"].strip().casefold() in junk:
            db.run("DELETE FROM tickets WHERE id=?", (t["id"],))
    for u in db.rows("SELECT id,login FROM users WHERE role<>'admin'"):
        known_demo = u["id"] == "520ccd36ce0c42dda26aad7c0bff7b02" and u["login"] == "hui"
        if known_demo or u["login"].casefold() in junk:
            db.run("DELETE FROM tokens WHERE uid=?", (u["id"],))
            db.run("UPDATE users SET login=?,active=0 WHERE id=?", ("archive-" + u["id"], u["id"]))


def upgrade(db):
    for name, operation in (("table_cells_v1", repair_tables), ("clean_demo_v1", clean_demo)):
        if not db.one("SELECT name FROM schema_steps WHERE name=?", (name,)):
            operation(db)
            db.run("INSERT INTO schema_steps VALUES (?)", (name,))
    db.run("""INSERT INTO faq_phrases SELECT question,id FROM faq WHERE true
              ON CONFLICT(question) DO NOTHING""")
