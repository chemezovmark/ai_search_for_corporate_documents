"""Retrieval never generates policy text. Embeddings are optional ranking signals."""
import json
import os
import re
from functools import lru_cache
from collections import Counter
from difflib import SequenceMatcher
from urllib.request import Request, urlopen

STOP = set("и в во на кто как что это для по из от у к с со за при какой какая какое какие ли мне я чем мой где когда можно нужно должен должна делает делает ли бы быть чём если после до или а об о под над надо сколько".split())
END = re.compile(r"(иями|ями|ами|ого|его|ому|ему|ыми|ими|ение|ения|ению|ания|ание|ает|яют|ют|ить|ать|ые|ий|ой|ая|ую|ах|ях|ов|ам|ом|ем|ы|а|у|е|и|я)$")


def words(s):
    return [w for w in re.findall(r"[a-zа-я0-9]+", s.lower().replace("ё", "е"))
            if w not in STOP]


# Synonyms apply to matching only. Evidence and the original question stay intact.
VARIANTS = {
    "оформить": "оформлять оформляется оформляются оформляться оформить оформляют оформляется оформлен",
    "создать": "создать создается создаются создает создают создавать",
    "назначить": "назначить назначает назначают назначается назначение назначен",
    "подписать": "подписать подписывает подписывают подписывает подписания",
    "проверить": "валидирует валидировать проверяет проверить проверяют",
    "день": "день дней дня днях",
    "срок": "срок сроки сроках",
    "оценка": "оценка оценки оценку оценок оценкам",
    "расчет": "расчет расчета расчету расчеты расчетов",
    "направить": "отправить направить отправляет направляет",
}
CANONICAL = {variant:lemma for lemma,forms in VARIANTS.items() for variant in forms.split()}


@lru_cache(maxsize=8192)
def stems(s):
    return {CANONICAL.get(w, END.sub("", w) if len(w)>4 else w) for w in words(s)}


@lru_cache(maxsize=1024)
def vector(s):
    url = os.getenv("OLLAMA_URL")
    if not url or not os.getenv("EMBED_MODEL"):
        return []
    req = Request(url.rstrip("/") + "/api/embed", json.dumps({
        "model": os.environ["EMBED_MODEL"], "input": s[:6000]}).encode(),
        {"Content-Type": "application/json"})
    with urlopen(req, timeout=40) as response:
        return json.load(response)["embeddings"][0]


def annotate(parts):
    counts = Counter()
    for p in parts:
        tags = Counter(words(p["quote"])).most_common(10)
        p["tags"] = " ".join(t for t, _ in tags)
        counts.update(words(p["quote"]))
        p["vector"] = vector(p["heading"] + " " + p["quote"])
    heads = list(dict.fromkeys(p["heading"] for p in parts if p["heading"]))
    result = dict(parts=parts, tags=", ".join(t for t, _ in counts.most_common(10)),
                summary=" • ".join(heads[:5]) or (parts[0]["quote"][:220] if parts else ""))
    if os.getenv("TAG_MODEL") and parts:
        # The model writes metadata only. Original quotations remain immutable.
        url = os.environ["OLLAMA_URL"].rstrip("/") + "/api/generate"
        for p in parts:
            prompt = ("Извлеки до 8 смысловых тегов и краткую аннотацию. "
                      "Верни JSON с массивом tags и строкой summary. Текст регламента:\n" + p["quote"][:6000])
            req = Request(url, json.dumps(dict(model=os.environ["TAG_MODEL"], prompt=prompt,
                          format="json", stream=False)).encode(), {"Content-Type":"application/json"})
            with urlopen(req, timeout=90) as response:
                meta = json.loads(json.load(response)["response"])
            tags = meta.get("tags")
            if isinstance(tags,list):
                p["tags"] += " " + " ".join(t[:80] for t in tags[:8] if isinstance(t,str))
            p["annotation"] = str(meta.get("summary",""))[:400]
        result["summary"] = " ".join(p["annotation"] for p in parts[:5]) or result["summary"]
        result["tags"] = ", ".join(t for t,_ in Counter(w for p in parts for w in words(p["tags"])).most_common(14))
    return result


def rank(question, rows):
    query = stems(question)
    if not query:
        return []
    emb = vector(question)
    from neural.retrieval import PassageIndex, tokens
    index=PassageIndex(rows)
    retrieved=index.search(question,emb)
    terms=set(tokens(question))
    # Also consider equally scoring documents in short exact queries via the legacy
    # typo path if BM25 cannot find an exact term anywhere.
    candidates=retrieved or rows
    ranked=[]
    for position,row in enumerate(candidates):
        body=stems(row["quote"])
        hits=query & body
        fuzzy=sum(any(len(q)>=5 and len(b)>=5 and abs(len(q)-len(b))<=2
                      and SequenceMatcher(None,q,b).ratio()>=.82 for b in body)
                  for q in query-hits)
        coverage=(len(hits)+.72*fuzzy)/len(query)
        matches=terms.intersection(tokens(row["quote"]))
        if terms:
            coverage=max(coverage,len(matches)/len(terms))
        context=len(query & stems(row["heading"]+" "+row["tags"]+" "+row.get("doc_tags","")))/len(query)
        prior=1/(1+position/15) if retrieved else 0
        score=.83*coverage+.10*context+.07*prior
        if coverage:
            ranked.append(dict(id=row["id"],score=round(score,4),coverage=coverage))
    return sorted(ranked,key=lambda r:-r["score"])
