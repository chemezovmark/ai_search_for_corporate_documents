"""Conservative offline reading of simple subject/action statements from current evidence."""
import re

from neural.retrieval import PassageIndex, tokens
from controller.analysis import ACTOR
from controller.language import clean_clause,missing_condition

LIGHT=set(tokens("кто именно отвечает сотрудник является должен ответственным порядок выполнения необходимо скажите пожалуйста подскажите"))
ASK_ACTOR=re.compile(r"\b(?:кто|кем|на кого)\b",re.I)


def actor_answer(question,filtered,rows):
    if not ASK_ACTOR.search(question) or re.search(r"\b(если|или|не|все|каждого|и кому|и кто)\b",question,re.I):
        return None
    terms=set(tokens(filtered))-LIGHT
    if len(terms)<2:
        return None
    matches=[]
    for p in PassageIndex(rows).search(filtered)[:18]:
        for sentence in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])):
            actor=ACTOR.fullmatch(sentence)
            if not actor or not (actor[1].isupper() or actor[1][0].isupper()):
                continue
            if not terms.issubset(tokens(sentence)) or missing_condition(question,sentence):
                continue
            if re.search(r"\b(?:если|только|кроме|после|перед|при|условии)\b",sentence,re.I):
                continue
            matches.append((actor[1],p,sentence))
    if matches and len({a.casefold() for a,_,__ in matches})==1:
        return matches[0]
    return None

RELATION=re.compile(r"^За (.{6,240}?)\s+(?:отвечает|нес[её]т ответственность)\s+([^.;:]{2,85})[.!]?$",re.I)
GENERIC=set(tokens("эта информация данные документ действие процесс порядок этап выполнение предыдущий каждый участник сотрудник компания установленный"))


def role_evidence(question,rows):
    """Find explicit responsibility statements, partitioned by scope. Never infer signatory authority."""
    if not re.search(r"кто|ответственн|контролир|обязанност|должностн",question,re.I):
        return []
    query=set(tokens(question))-LIGHT-GENERIC
    if not query:
        return []
    found=[]
    for p in rows:
        for sentence in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])):
            m=RELATION.fullmatch(sentence)
            if not m:
                continue
            duty=set(tokens(m[1]))
            overlap=len(query & duty)
            if overlap>=2 and overlap/min(5,len(query))>=.55:
                found.append((overlap/max(1,len(query))+.1*overlap/max(1,len(duty)),p,m[1],m[2],sentence))
    found.sort(key=lambda item:-item[0])
    seen=set()
    keep=[]
    for hit in found:
        if hit[1]["doc"] not in seen:
            keep.append(hit)
            seen.add(hit[1]["doc"])
    return keep[:3]


def rework_examples(q,rows):
    """Find who returned which object to whom. Do not infer a second approval step."""
    if not re.search(r"доработ|вернул[аи] на исправлен",q,re.I):
        return []
    examples=[]
    for p in PassageIndex(rows).search(q):
        if not re.search(r"возвращ|вернул|вернута",p["quote"],re.I):
            continue
        for span in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])):
            if re.search(r"возвращает.{2,140}на доработку",span,re.I) and len(span)<450:
                if p["heading"] not in {item[0]["heading"] for item in examples}:
                    examples.append((p,span))
                break
        if len(examples)==3:
            break
    return examples
