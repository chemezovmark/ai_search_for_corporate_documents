import argparse
import getpass
import os
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from controller.api import app
from controller.auth import password
from knowledge.migrations import upgrade
from knowledge.store import SCHEMA, index, key, transaction


def init(demo=False):
    with transaction(True) as db:
        for table in SCHEMA:
            db.run("CREATE TABLE IF NOT EXISTS "+table)
        for col,table in [("doc","parts"),("uid","tickets"),("state","tickets"),("ts","audit"),("state","searches"),("faq","faq_phrases")]:
            db.run(f"CREATE INDEX IF NOT EXISTS idx_{table}_{col} ON {table}({col})")
        if not db.one("SELECT name FROM schema_steps WHERE name=?",("ignore_words_v2",)):
            from controller.query import DEFAULT_IGNORE
            for word in DEFAULT_IGNORE:
                db.run("INSERT INTO ignore_words VALUES (?) ON CONFLICT(word) DO NOTHING",(word,))
            db.run("INSERT INTO schema_steps VALUES (?)",("ignore_words_v2",))
        upgrade(db)
        accounts=[("admin","admin")]
        if demo:
            accounts.extend([("employee","employee"),("quality","support")])
        for login,role in accounts:
            if db.one("SELECT id FROM users WHERE login=?",(login,)):
                continue
            pw=os.getenv("ADMIN_PASSWORD") if role=="admin" else None
            pw=pw or ("Demo-"+login+"-2026" if demo else getpass.getpass("Пароль администратора: "))
            if len(pw)<10:
                raise ValueError("Пароль должен содержать минимум 10 символов.")
            db.run("INSERT INTO users VALUES (?,?,?,?,1)",(key(),login,password(pw),role))
        for path in sorted(Path(os.getenv("SEED_DIR",".")).glob("*.docx")):
            if not db.one("SELECT name FROM seed_imports WHERE name=?",(path.name,)):
                index(db,key(),path.name,path.read_bytes(),{"type":"Регламент"})
                db.run("INSERT INTO seed_imports VALUES (?)",(path.name,))
                print("Индексирован:",path.name,flush=True)


class Threaded(ThreadingMixIn, WSGIServer):
    daemon_threads=True


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["init","demo","serve"])
    parser.add_argument("--port",type=int,default=8000)
    parser.add_argument("--ai",action="store_true",help="Использовать локальную модель Ollama")
    args=parser.parse_args()
    if args.ai:
        import json
        from urllib.request import urlopen
        url=(os.getenv("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
        model=os.getenv("ANSWER_MODEL") or "qwen3.5:4b"
        os.environ.update(OLLAMA_URL=url,ANSWER_MODEL=model)
        try:
            with urlopen(url+"/api/tags",timeout=5) as response:
                installed={entry["name"] for entry in json.load(response)["models"]}
        except (OSError,ValueError,KeyError):
            parser.exit(2,"Ollama недоступна. Запустите ollama serve и повторите запуск.\n")
        if model not in installed and model+":latest" not in installed:
            parser.exit(2,f"Загрузите выбранную модель: ollama pull {model}\n")
        print("Локальная модель:",model,flush=True)
    if args.command!="serve":
        init(args.command=="demo")
    if args.command!="init":
        print(f"http://127.0.0.1:{args.port}",flush=True)
        with make_server("127.0.0.1",args.port,app,server_class=Threaded) as server:
            server.serve_forever()
