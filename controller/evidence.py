"""Conservative offline reading of simple subject/action statements from current evidence."""
import re
from typing import NamedTuple

from neural.retrieval import PassageIndex, tokens
from controller.analysis import ACTOR, reference, section_title
from controller.language import clean_clause,missing_condition

LIGHT=set(tokens("кто именно отвечает сотрудник является должен ответственным порядок выполнения необходимо скажите пожалуйста подскажите"))
ASK_ACTOR=re.compile(r"\b(?:кто|кем|на кого|какой сотрудник)\b",re.I)
RELATION=re.compile(r"^За (.{6,240}?)\s+(?:отвечает|нес[её]т ответственность)\s+([^.;:]{2,85})[.!]?$",re.I)

# Only direct, affirmative descriptions of the handoff qualify as evidence.
# Keep quoted actions and conditions intact. A nearby role alone proves nothing.
_SUBJECT = r"(?P<actor>[А-ЯЁA-Z][\w-]*(?: (?:проекта|пресейла|отдела|департамента|подразделения|по продаже решений))?)"
_HANDOFF = re.compile(
    r"^(?:Далее |Затем )?" + _SUBJECT + r"\s+(?:"
    r"(?:переда[её]т|отправляет|направляет|прикладывает|вкладывает)\s+"
    r"(?:пакет\s+|комплект\s+|все\s+|необходимые\s+)*(?:документ|материал)|"
    r"созда[её]т\s+[^.!?;\n]{1,160}?(?:и вкладывает|и прикладывает|, прикладывая)\s+"
    r"(?:следующие данные:|(?:всю необходимую |все )?документ))"
)
_PAPER = re.compile(r"документ|\bТКП\b|договор|техническ\w+ задан", re.I)
_HANDOFF_FILLER = set(tokens("кто кем какой сотрудник ответственный отвечает должен передача "
                             "документы документация материалы пакет комплект следующий этап "
                             "между этапами именно за это из сотрудников"))


class Handoff(NamedTuple):
    part: dict
    stage: str
    actor: str
    citations: list


def handoff_focus(question):
    """None for other intents, otherwise the terms specifying this transition."""
    if not (ASK_ACTOR.search(question)
            and re.search(r"\b(?:переда|передач|отправ|направ|прикладыва)\w*", question)
            and re.search(r"\b(?:документ|материал)\w*", question)
            and re.search(r"этап|стади|инициац|пресейл|запуск|старт", question)):
        return None
    if re.search(r"\b(?:не|без|кроме|только|если|до|после|или|всех|кажд\w*|почему|когда|сколько)\b", question):
        return None
    return {term for term in set(tokens(question)) - _HANDOFF_FILLER
            if not term.startswith(("переда", "направ", "отправ", "прикладыва", "документ"))}


def handoff_context(p, lead, actor, context):
    citations = [reference(p, lead)]
    following = next(context.neighbors(p, (1,)), None)
    if not following:
        return actor, citations
    step = clean_clause(following["quote"]).splitlines()[0]
    continuation = re.match(r"(?:Далее|Затем)\s+" + re.escape(actor)
                            + r"(?:/([А-ЯЁ][а-яё -]+?))?\s+(?:нажимает|запрашивает|направляет|отправляет)\b", step)
    if not continuation:
        return actor, citations
    if continuation[1]:
        actor += " (" + continuation[1].lower() + ")"
    citations.append(reference(following, step))

    # Include a deadline only when it names the command in the preceding step.
    command = re.search(r"«(\w+?)(?:ить|ать) ([\w -]+)»", step)
    last = next(context.neighbors(following, (1,)), None)
    if command and last:
        deadline = clean_clause(last["quote"]).splitlines()[0]
        action = " ".join(command.groups())
        if (deadline.casefold().startswith(action.casefold() + " ")
                and re.search(r"до начала|не позднее|в течение", deadline, re.I)):
            citations.append(reference(last, deadline))
    return actor, citations


def handoff_options(ranked, context, focus, question):
    # A bag of words cannot distinguish "from A to B" from "from B to A".
    transition = re.search(r"\b(?:с|со|из|от)\s+([^?!,]+?)\s+(?:на|в|к)\s+([^?!,]+)", question)
    destination = set(tokens(transition[2])) - _HANDOFF_FILLER if transition else set()
    options = []
    for p in ranked:
        if not p["heading"] or not _PAPER.search(p["quote"]):
            continue
        lead = clean_clause(p["quote"]).splitlines()[0]
        direct = _HANDOFF.match(lead)
        duty = RELATION.fullmatch(lead)
        if direct:
            actor = direct["actor"]
        elif duty and re.match(r"(?:организацию )?передач[уи] (?:пакета |комплекта )?документ", duty[1], re.I):
            actor = duty[2]
        else:
            continue
        preceding = list(context.neighbors(p, (-1,)))
        if destination and not destination.issubset(tokens(p["heading"] + " " + p["name"])):
            continue
        subject = " ".join([p["name"], p["heading"], p["quote"]] + [row["quote"] for row in preceding])
        if not focus.issubset(tokens(subject)):
            continue
        actor, citations = handoff_context(p, lead, actor, context)
        options.append(Handoff(p, section_title(p), actor, citations))
    return options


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

GENERIC=set(tokens("эта информация данные документ действие процесс порядок этап выполнение предыдущий каждый участник сотрудник компания установленный"))


def role_evidence(question,rows):
    """Find explicit responsibility statements, partitioned by scope. Never infer signatory authority."""
    if not (ASK_ACTOR.search(question) or re.search(r"ответственн|контролир|обязанност|должностн",question,re.I)):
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
