"""Private inference API, or direct calls for the single-process demo."""
import json
import os
from urllib.request import Request, urlopen
from neural.answer import write_answer
from neural.search import annotate
from neural.cache import search
from neural.research import research


def configured_model():
    return os.getenv("ANSWER_MODEL","") if os.getenv("OLLAMA_URL") else ""


METHODS={"annotate":annotate,"rank":search,"answer":write_answer,"research":research,"model":configured_model}


def infer(method, *args):
    url = os.getenv("NEURAL_URL")
    if not url:
        return METHODS[method](*args)
    req = Request(url + "/" + method, json.dumps(args, ensure_ascii=False).encode(),
                  {"Content-Type": "application/json"})
    with urlopen(req, timeout=300) as res:
        return json.load(res)


def app(env, start):
    fn = METHODS.get(env["PATH_INFO"].removeprefix("/"))
    if not fn or env["REQUEST_METHOD"] != "POST":
        start("404 Not Found", [])
        return [b""]
    args = json.load(env["wsgi.input"]) if "CONTENT_LENGTH" not in env else json.loads(
        env["wsgi.input"].read(int(env["CONTENT_LENGTH"])))
    data = json.dumps(fn(*args), ensure_ascii=False).encode()
    start("200 OK", [("Content-Type","application/json")])
    return [data]
