"""One transaction per controller operation. PostgreSQL in Compose, SQLite locally."""
import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4

SCHEMA = [
    "ignore_words (word TEXT PRIMARY KEY)",
    "schema_steps (name TEXT PRIMARY KEY)",
    "corpus (id INTEGER PRIMARY KEY, revision TEXT NOT NULL)",
    "seed_imports (name TEXT PRIMARY KEY)",
    "users (id TEXT PRIMARY KEY, login TEXT UNIQUE NOT NULL, password TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)",
    "tokens (id TEXT PRIMARY KEY, uid TEXT REFERENCES users(id), expires BIGINT NOT NULL)",
    "docs (id TEXT PRIMARY KEY, name TEXT NOT NULL, data BYTEA NOT NULL, meta TEXT NOT NULL, tags TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL)",
    "parts (id TEXT PRIMARY KEY, doc TEXT REFERENCES docs(id) ON DELETE CASCADE, ordinal INTEGER, ref TEXT, heading TEXT, quote TEXT, tags TEXT, vector TEXT)",
    "tickets (id TEXT PRIMARY KEY, uid TEXT REFERENCES users(id), question TEXT, state TEXT, messages TEXT, choices TEXT, rating TEXT, updated BIGINT)",
    "faq (id TEXT PRIMARY KEY, question TEXT UNIQUE NOT NULL, answer TEXT, doc TEXT REFERENCES docs(id) ON DELETE CASCADE, part TEXT REFERENCES parts(id) ON DELETE CASCADE, quality TEXT)",
    "faq_phrases (question TEXT PRIMARY KEY, faq TEXT NOT NULL REFERENCES faq(id) ON DELETE CASCADE)",
    """searches (id TEXT PRIMARY KEY, seq BIGINT UNIQUE NOT NULL, uid TEXT NOT NULL REFERENCES users(id),
       state TEXT NOT NULL, payload TEXT NOT NULL, result TEXT, attempt TEXT, touched BIGINT NOT NULL)""",
    "audit (id TEXT PRIMARY KEY, uid TEXT, action TEXT, target TEXT, ts BIGINT)"
]


def key():
    return uuid4().hex


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Store:
    def __init__(self, repeatable=True):
        self.pg = bool(os.getenv("DATABASE_URL"))
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            self.conn = psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)
            if repeatable:
                self.conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        else:
            self.conn = sqlite3.connect(os.getenv("SQLITE_PATH","regulations.sqlite3"), timeout=60)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.create_function("casefold", 1, str.casefold, deterministic=True)

    def run(self, sql, args=()):
        return self.conn.execute(sql.replace("?", "%s") if self.pg else sql, args)

    def rows(self, sql, args=()):
        return [dict(x) for x in self.run(sql,args).fetchall()]

    def one(self, sql, args=()):
        rows = self.rows(sql,args)
        return rows[0] if rows else None

    def log(self, uid, action, target):
        now = int(time.time())
        self.run("DELETE FROM audit WHERE ts < ?", (now-86400*int(os.getenv("AUDIT_DAYS","90")),))
        self.run("INSERT INTO audit VALUES (?,?,?,?,?)",(key(), uid, action, target, now))


@contextmanager
def transaction(write=False, repeatable=True):
    db = Store(repeatable)
    try:
        if write and not db.pg:
            db.run("BEGIN IMMEDIATE")
        yield db
        db.conn.commit()
    except Exception:
        db.conn.rollback()
        raise
    finally:
        db.conn.close()


def invalidate(db):
    db.run("INSERT INTO corpus VALUES (1,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",(key(),))


def index(db, doc, name, raw, meta):
    from knowledge.documents import clauses
    from neural.api import infer
    parsed = infer("annotate", clauses(name, raw))
    status = "indexed" if parsed["parts"] else "needs_ocr"
    db.run("INSERT INTO docs VALUES (?,?,?,?,?,?,?)",
           (doc, name, raw, json.dumps(meta), parsed["tags"], parsed["summary"],status))
    for i,p in enumerate(parsed["parts"],1):
        db.run("INSERT INTO parts VALUES (?,?,?,?,?,?,?,?)",
               (key(),doc,i,p["ref"],p["heading"],p["quote"],p["tags"],json.dumps(p["vector"])))
    invalidate(db)
