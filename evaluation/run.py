"""Replay each question independently using a temporary, freshly seeded application DB."""
import argparse
import csv
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from manage import init
from controller.service import ask
from knowledge.store import transaction


def run(path, output, ai=False):
    if not ai:
        os.environ.update(OLLAMA_URL="",ANSWER_MODEL="",EMBED_MODEL="",TAG_MODEL="",NEURAL_URL="")
    elif not (os.getenv("NEURAL_URL") or os.getenv("OLLAMA_URL") and os.getenv("ANSWER_MODEL")):
        raise SystemExit("Для --ai задайте OLLAMA_URL и ANSWER_MODEL либо NEURAL_URL.")
    counts=Counter()
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(SQLITE_PATH=str(Path(temp)/"benchmark.sqlite3"), DATABASE_URL="", SEED_DIR=str(ROOT))
        init(True)
        with output.open("w",encoding="utf-8-sig",newline="") as file, transaction(True) as db:
            writer=csv.writer(file)
            writer.writerow(("number","topic","question","state","level","answer","choices","sources","table","evidence"))
            uid=db.one("SELECT id FROM users WHERE role='employee'")["id"]
            number=0
            topic=None
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                q=line.strip()
                if q.startswith("Тема "):
                    topic=q
                elif topic and q:
                    number+=1
                    t=ask(db,uid,q)
                    m=t["messages"][-1]
                    sources=m.get("sources") or ([m["source"]] if m.get("source") else [])
                    for source in sources:
                        current=db.one("SELECT doc,quote,ref FROM parts WHERE id=?",(source["id"],))
                        if (not current or any(current[k]!=source[k] for k in ("doc","quote","ref"))
                            or source.get("excerpt","") not in current["quote"]):
                            raise ValueError(f"Invalid source for question {number}")
                    counts[t["state"]]+=1
                    writer.writerow((number,topic,q,t["state"],m.get("level") or "",m["text"],
                                     " | ".join(c["label"] for c in t["choices"]),
                                     " | ".join(s["name"]+" "+s["ref"] for s in sources),
                                     json.dumps(m.get("table",{}),ensure_ascii=False),
                                     json.dumps([s.get("excerpt",s["quote"]) for s in sources],ensure_ascii=False)))

    print(dict(counts))

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("questions",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--ai",action="store_true")
    args=parser.parse_args()
    run(args.questions,args.output,args.ai)
