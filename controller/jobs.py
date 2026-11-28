"""Shared FIFO search queue. Only admission, claiming and publication take write locks."""
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

from controller.errors import error_details, field, require
from controller.service import draft_question, draft_reply, persist_draft, ticket_view
from knowledge.store import key, transaction

LEASE = 45
_guard = threading.Lock()
_runner = None
_wake = threading.Event()


def lock_queue(db):
    if db.pg:
        db.run("LOCK TABLE searches IN SHARE ROW EXCLUSIVE MODE")


def status(db, uid, jid):
    # Read the state and its position from one snapshot, even while another
    # worker claims a job or a different user cancels a queued request.
    job = db.one("""SELECT s.id,s.state,s.result,
                    CASE WHEN s.state='queued' AND EXISTS (
                        SELECT 1 FROM searches WHERE state IN ('queued','running') AND id<>s.id)
                    THEN (SELECT COUNT(*) FROM searches WHERE state='queued' AND seq<=s.seq) END AS position
                    FROM searches s WHERE s.id=? AND s.uid=?""", (jid, uid))
    require(job, "Поиск не найден.", 404)
    result = job.pop("result")
    return {**job, **(json.loads(result) if result else {})}


def access(db, uid, method, obj, data, synchronous=False):
    if method == "POST" and not obj:
        payload = {"synchronous": synchronous}
        if "ticket" in data:
            tid = field(data, "ticket", 64)
            require(db.one("SELECT id FROM tickets WHERE uid=? AND id=?", (uid, tid)), "Обращение не найдено.", 404)
            payload["ticket"] = tid
            if data.get("choice"):
                payload["choice"] = field(data, "choice", 160)
            else:
                payload["text"] = field(data, "text", 1000)
        else:
            payload["question"] = field(data, "question", 1500)
            if data.get("doc"):
                doc = field(data, "doc", 64)
                require(db.one("SELECT id FROM docs WHERE id=? AND status='indexed'", (doc,)), "Документ недоступен.", 404)
                payload["doc"] = doc
        jid = data.get("request_id", key())
        require(isinstance(jid, str) and re.fullmatch(r"[a-f0-9]{32}", jid))
        db.run("DELETE FROM searches WHERE state IN ('done','failed','cancelled') AND touched<?",
               (int(time.time()) - 3600,))
        existing = db.one("SELECT * FROM searches WHERE id=?", (jid,))
        if existing:
            require(existing["uid"] == uid and json.loads(existing["payload"]) == payload,
                    "Идентификатор запроса уже использован.", 409)
            return status(db, uid, jid)
        seq = db.one("SELECT COALESCE(MAX(seq),0)+1 AS next FROM searches")["next"]
        db.run("INSERT INTO searches VALUES (?,?,?,'queued',?,NULL,NULL,?)",
               (jid, seq, uid, json.dumps(payload), int(time.time())))
        obj = jid
    elif method == "DELETE" and obj:
        db.run("""UPDATE searches SET state='cancelled',attempt=NULL,touched=?
                  WHERE id=? AND uid=? AND state IN ('queued','running')""", (int(time.time()), obj, uid))
    else:
        require(method == "GET" and obj, "Маршрут не найден.", 404)
    return status(db, uid, obj)


def claim():
    now = int(time.time())
    with transaction(True, repeatable=False) as db:
        lock_queue(db)
        active = db.one("SELECT touched FROM searches WHERE state='running'")
        if active and active["touched"] > now - LEASE:
            return None
        if active:
            db.run("UPDATE searches SET state='queued',attempt=NULL WHERE state='running'")
        job = db.one("SELECT id,payload FROM searches WHERE state='queued' ORDER BY seq LIMIT 1")
        if job:
            job["attempt"] = key()
            db.run("UPDATE searches SET state='running',attempt=?,touched=? WHERE id=?",
                   (job["attempt"], now, job["id"]))
        return job


def corpus(db, lock=False):
    return db.one("SELECT revision FROM corpus WHERE id=1" + (" FOR SHARE" if lock and db.pg else ""))


def perform(jid, attempt):
    try:
        with transaction() as db:
            job = db.one("SELECT uid,payload FROM searches WHERE id=? AND attempt=?", (jid, attempt))
            if not job:
                return
            uid = job["uid"]
            payload = json.loads(job["payload"])
            version = corpus(db)
            original = None
            if "ticket" in payload:
                original = db.one("SELECT * FROM tickets WHERE id=? AND uid=?", (payload["ticket"], uid))
                require(original and original["state"] in ("answered","reviewed","pending","clarify"),
                        "Обращение изменилось.", 409)
                draft = draft_reply(db, ticket_view(original), payload)
            else:
                if payload.get("doc"):
                    require(db.one("SELECT id FROM docs WHERE id=?", (payload["doc"],)), "Документ недоступен.", 404)
                draft = draft_question(db, uid, payload["question"], payload.get("doc"))
        with transaction(True, repeatable=False) as db:
            lock_queue(db)
            if not db.one("SELECT id FROM searches WHERE id=? AND attempt=? AND state='running'", (jid, attempt)):
                return
            require(db.one("SELECT id FROM users WHERE id=? AND active=1 AND role='employee'", (uid,)),
                    "Учётная запись недоступна.", 403)
            if original:
                sql = "SELECT * FROM tickets WHERE id=?" + (" FOR UPDATE" if db.pg else "")
                require(db.one(sql, (draft["id"],)) == original, "Обращение обновилось. Откройте его ещё раз.", 409)
            if corpus(db, True) != version:
                db.run("UPDATE searches SET state='queued',attempt=NULL WHERE id=?", (jid,))
                return
            if original:
                db.log(uid, "POST tickets", draft["id"])
            persist_draft(db, draft, create=original is None)
            db.run("UPDATE searches SET state='done',result=?,attempt=NULL,touched=? WHERE id=?",
                   (json.dumps({"ticket": draft}, ensure_ascii=False), int(time.time()), jid))
    except Exception as exc:
        code, msg = error_details(exc)
        fail(jid, attempt, code, msg)


def fail(jid, attempt, code=503, msg="Не удалось выполнить поиск. Повторите запрос."):
    with transaction(True, repeatable=False) as db:
        db.run("""UPDATE searches SET state='failed',result=?,attempt=NULL,touched=?
                  WHERE id=? AND attempt=?""", (json.dumps(dict(error=msg, code=code)), int(time.time()), jid, attempt))


def run_job(job):
    jid, attempt = job["id"], job["attempt"]
    # The synchronous compatibility API runs in the host interpreter. Browser jobs
    # have a separate process so cancellation interrupts even blocking inference I/O.
    process = None
    if json.loads(job["payload"])["synchronous"]:
        thread = threading.Thread(target=perform, args=(jid, attempt), daemon=True)
        thread.start()
        alive = thread.is_alive
    else:
        env = os.environ.copy()
        env["SQLITE_PATH"] = os.path.abspath(env.get("SQLITE_PATH", "regulations.sqlite3"))
        process = subprocess.Popen([sys.executable, "-m", "controller.jobs", jid, attempt],
                                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), env=env)
        alive = lambda: process.poll() is None
    try:
        heartbeat = time.monotonic()
        while alive():
            _wake.wait(.25)
            _wake.clear()
            with transaction() as db:
                owned = db.one("SELECT id FROM searches WHERE id=? AND attempt=?", (jid, attempt))
            if not owned:
                break
            if time.monotonic() - heartbeat >= LEASE / 3:
                with transaction(True) as db:
                    db.run("UPDATE searches SET touched=? WHERE id=? AND attempt=?", (int(time.time()), jid, attempt))
                heartbeat = time.monotonic()
    finally:
        if process and process.poll() is None:
            process.terminate()
            process.wait()
    fail(jid, attempt)  # Only affects a child that exited without publishing.


def drain():
    global _runner
    while True:
        with _guard:
            job = claim()
            if not job:
                _runner = None
                return
        try:
            run_job(job)
        except Exception:
            logging.exception("search_worker_failed")
            fail(job["id"], job["attempt"])


def start():
    global _runner
    with _guard:
        _wake.set()
        if _runner is None or not _runner.is_alive():
            _runner = threading.Thread(target=drain, daemon=True)
            _runner.start()


if __name__ == "__main__":
    from neural.model_io import cancellable
    cancellable.set(True)
    perform(sys.argv[1], sys.argv[2])
