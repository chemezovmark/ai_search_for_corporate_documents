"""Fielded BM25 passage retrieval with domain aliases and optional semantic candidates."""
import math
import re
from collections import Counter
from functools import lru_cache

from neural.search import CANONICAL, words


class ClauseContext:
    """Adjacent indexed clauses, in the original document and section."""

    def __init__(self, rows):
        self.by_position = {(p["doc"], p["ordinal"]): p for p in rows if p.get("ordinal") is not None}

    def neighbors(self, passage, offsets):
        if not passage.get("heading") or passage.get("ordinal") is None:
            return
        for offset in offsets:
            neighbor = self.by_position.get((passage["doc"], passage["ordinal"] + offset))
            if neighbor and neighbor["heading"] == passage["heading"]:
                yield neighbor

# Keep the first group of each family as its canonical retrieval term.
FAMILIES = (
    ("подпис", "подписан", "подписыв"), ("ответств","ответствен","отвеча"),
    ("провер","проверя","верифиц","валидир"), ("запуск","инициаци","инициир","запуст","старт"),
    ("заверш","закрыти","закрыва"), ("соглас","согласован","согласовыва"),
    ("переда","передач"), ("назнач","назначен"), ("исправ","устран"),
    ("обязан","функци"), ("этап","стади"), ("задач","поручен"),
    ("контрол","отслежив"), ("срок","дедлайн"), ("оплат","платеж"),
    ("сотрудник","работник"), ("подрядчик","субподрядчик"),
)
TAIL=re.compile(r"(?:иями|ами|ями|ого|его|ому|ему|ыми|ими|ения|ение|ению|аний|ание|ания|ах|ях|ов|ев|ам|ям|ом|ем|ую|ая|ые|ый|ий|ой|ых|их|ие|ей|а|и|ы|у|е|я)$")
FILLER=set("этот этого стороны пожалуйста необходимо выполнить предусмотрен предусмотрены описан описаны информация информации какой какие документах согласно некоторый можно".split())


@lru_cache(maxsize=32768)
def tokens(text):
    text=re.sub(r"руководител[ьяюем]+\s+проект[а-я]*","рп",text.lower().replace("ё","е"))
    result=[]
    for w in words(text):
        if w in FILLER:
            continue
        w=CANONICAL.get(w,w)
        family=next((group[0] for group in FAMILIES if w.startswith(group)),None)
        result.append(family or (TAIL.sub("",w) if len(w)>4 else w))
    return tuple(result)


@lru_cache(maxsize=8192)
def fields(quote, heading, tags, name):
    body=Counter(tokens(quote))
    return body, set(tokens(heading)), set(tokens(tags)), set(tokens(name))


class PassageIndex:
    def __init__(self, rows):
        self.items=[]
        self.df=Counter()
        for p in rows:
            body,heading,tags,name=fields(p["quote"],p["heading"],p["tags"]+" "+p.get("doc_tags",""),p.get("name",""))
            vocabulary=body.keys() | heading | tags | name
            self.df.update(vocabulary)
            self.items.append((p,body,heading,tags,name,sum(body.values())))
        self.average=sum(x[-1] for x in self.items)/max(1,len(rows)) or 1

    def search(self, query, embedding=()):
        terms=set(tokens(query))
        n=len(self.items)
        weights={t:math.log1p((n-self.df[t]+.5)/(self.df[t]+.5)) for t in terms}
        ranked=[]
        for p,body,heading,tags,name,length in self.items:
            score=0
            for t,idf in weights.items():
                tf=body[t]+2*(t in heading)+.6*(t in tags)+.7*(t in name)
                if tf:
                    score+=idf*tf*2.2/(tf+1.2*(.3+.7*length/self.average))
            dense=0
            vec=p.get("vector") or []
            if embedding and len(embedding)==len(vec):
                a=math.sqrt(sum(x*x for x in embedding)*sum(x*x for x in vec))
                dense=sum(x*y for x,y in zip(embedding,vec))/a if a else 0
            if score or dense>0:
                ranked.append((p,score,dense))
        # Reciprocal rank fusion prevents uncalibrated vector values from masking lexical evidence.
        hits=Counter()
        for axis in (1,2):
            order=sorted((x for x in ranked if x[axis]>0),key=lambda x:-x[axis])[:40]
            for i,(p,_,__) in enumerate(order):
                hits[p["id"]]+=1/(20+i)
        return [p for p,_,__ in sorted(ranked,key=lambda x:-hits[x[0]["id"]]) if hits[p["id"]]]
