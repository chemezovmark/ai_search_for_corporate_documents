import json
import os
import re
import time
from controller.language import GUIDE, PERSONAL, deadline_matches, deadline_options, clean_clause, conversation_text, has_work_context, missing_condition, plain_answer
from controller.query import ignore_words, query_text
from controller import routing
from controller.analysis import build_view, conflict_pair, initiation_materials, reference, sections, section_title
from controller.evidence import actor_answer, role_evidence, rework_examples
from knowledge.store import key
from neural.api import infer
from neural.search import END, stems, words

SOURCE_SQL = """SELECT p.id,p.doc,p.ref,p.heading,p.quote,p.tags,p.vector,d.name,d.tags AS doc_tags
                FROM parts p JOIN docs d ON p.doc=d.id"""


def normalized(text):
    return " ".join(re.findall(r"\w+",text.casefold().replace("ё","е")))


def resolve_choice(text, choices):
    """Accept either a button or an unambiguous typed document name."""
    def terms(value):
        value = re.sub(r"техническ[а-я]+", "тех", value.casefold())
        polarity = set(re.findall(r"\b(?:без|до|после|не|кроме|только)\b",value))
        return (stems(value) | polarity) - {"регламент", "документ", "дирекц", "дирекци"}
    query = terms(text)
    matches = [c["id"] for c in choices if query and query <= terms(c["label"])]
    return matches[0] if len(matches) == 1 else None


def message(role, text, source=None, level=None):
    return dict(role=role, text=text, source=source, level=level, time=int(time.time()))


def source(p):
    return {k:p[k] for k in ("id","doc","name","ref","quote")}


def intent_supported(question, quote):
    q = normalized(question)
    text = normalized(quote)
    if re.search(r"\b(когда|срок\w*|сколько времени)\b", q):
        if not re.search(r"\b(до|после|при|срок\w*|момент\w*|дн\w*|день|дней|недел\w*|час\w*|минут\w*|этап\w*|стади\w*|течение)\b",text):
            return False
    # Negative, causal and multi-part questions need explicit evidence or review.
    if " не " in " "+q+" " and " не " not in " "+text+" ":
        return False
    if q.startswith(("почему","зачем")) or re.search(r"\b(и кто|и когда|и почему|и как|и сколько)\b",q):
        return False
    return True


def conversational(reply=GUIDE):
    return "off_topic", message("agent",reply), []


def part_choice(p):
    lead = re.split(r"[:.!?]\s|\n",clean_clause(p["quote"]),maxsplit=1)[0]
    label = f"{p['ref']} · {lead[:118]}"
    return dict(id="part:"+p["id"],label=label)


def documented(text, sources, table=None, level="По регламентам"):
    m=message("agent",text,sources[0],level)
    m["sources"]=sources
    if table:
        m["table"]=table
    return "answered",m,[]


def process_choice(rows,scope,question,query=""):
    available={p["doc"]:p["name"] for p in rows}
    if not scope:
        facts=role_evidence(query,rows)
        m=message("agent",question)
        if facts:
            summaries=[f"В «{p['name'].removesuffix('.docx')}» за {duty[:1].lower()+duty[1:]} отвечает {actor} [{i}]."
                       for i,(_,p,duty,actor,_) in enumerate(facts,1)]
            m["text"]="\n".join(summaries+[question])
            m["sources"]=[reference(p,span) for _,p,__,___,span in facts]
        return "clarify",m,[dict(id=i,label=n) for i,n in available.items()]
    opts=list(sections(rows))
    if opts:
        from neural.retrieval import PassageIndex
        ranked=PassageIndex(opts).search(query or question)
        opts=(ranked or opts)[:8]
    return "clarify",message("agent","В каком разделе выбранного регламента происходит действие? Выберите этап или укажите его в сообщении."),[
        dict(id="section:"+p["id"],label=section_title(p)) for p in opts]


def decide(db, question, scope=None, part=None, branch=None, section=None):
    question, welcome = conversation_text(question)
    if welcome:
        return conversational(welcome)
    faq = db.one("""SELECT f.answer,f.quality,p.id,p.doc,p.ref,p.quote,d.name FROM faq f
                    JOIN parts p ON f.part=p.id JOIN docs d ON d.id=p.doc WHERE f.question=?""",
                 (normalized(question),))
    if not faq:
        # Only inflection and politeness may vary. Preserve order, negation and intent.
        def signature(s):
            return tuple(END.sub("",w) if len(w)>4 else w for w in normalized(s).split()
                         if w not in ("пожалуйста","подскажите","скажите"))
        sig = signature(question)
        similar = [f["id"] for f in db.rows("SELECT id,question FROM faq")
                   if signature(f["question"]) == sig]
        if len(similar)==1:
            faq = db.one("""SELECT f.answer,f.quality,p.id,p.doc,p.ref,p.quote,d.name FROM faq f
                         JOIN parts p ON f.part=p.id JOIN docs d ON d.id=p.doc WHERE f.id=?""",similar)
    if faq and (not scope or scope == faq["doc"]):
        answer=faq["answer"]
        if normalized(answer)==normalized(faq["quote"]):
            answer=plain_answer(question,faq["quote"]) or infer("answer",question,faq["quote"])
        if answer:
            return "reviewed", message("agent",answer,source(faq),faq["quality"]), []
        # Existing approved records can contain only an unedited source quotation.
        return escalate()
    q=question.casefold().replace("ё","е")
    help_text=routing.service_help(q)
    if help_text:
        return "info",message("agent",help_text,level="Справка сервиса"),[]
    if routing.instructions_without_evidence(q):
        return "info",message("agent","Я могу подтвердить исполнителя, срок или разрешение по пункту регламента либо по проверенному ответу службы качества. Укажите процесс и действие, которое хотите проверить.",level="Правила ответа"),[]
    if PERSONAL.search(question) and not has_work_context(question):
        return conversational()
    filtered = query_text(question, set(ignore_words(db)))
    if not words(filtered):
        return conversational()
    revision = db.one("SELECT revision FROM corpus WHERE id=1")
    rows = db.rows(SOURCE_SQL + (" WHERE p.doc=?" if scope else "") + " ORDER BY d.name,p.ordinal",
                   (scope,) if scope else ())
    if section:
        rows=[p for p in rows if p["heading"]==section]
    if part:
        rows = [row for row in rows if row["id"]==part]
    for row in rows:
        row["vector"] = json.loads(row["vector"])
    missing=routing.absent_subject(q,rows)
    if missing:
        return escalate(missing)
    if rows:
        reasoning=infer("research",question,filtered,rows) if branch is None and infer("model") else None
        if reasoning:
            action=reasoning["action"]
            if action=="answer":
                by_id={p["id"]:p for p in rows}
                claims=reasoning["claims"]
                if all(c["id"] in by_id and c["quote"] in by_id[c["id"]]["quote"] for c in claims):
                    cites=[reference(by_id[c["id"]],c["quote"]) for c in claims]
                    return documented("\n".join(c["text"]+f" [{i}]" for i,c in enumerate(claims,1)),cites,level="Ответ модели проверен по фрагментам")
            if action=="off_topic" and not (has_work_context(q) or routing.working_question(q)):
                return conversational()
            if action=="clarify":
                return "clarify",message("agent",reasoning["question"]),[]
            if action in ("missing","unverified") and not routing.analytical(q):
                return escalate("Подобранные пункты не подтверждают полный ответ на ваш вопрос.")
    if not part and branch is None:
        gap=routing.missing_facet(q,rows)
        if gap:
            return escalate(gap)
    if routing.conflict(q):
        pair=conflict_pair(question,rows)
        if pair:
            state,m,options=escalate("Нашла указанные пункты и приложила обе формулировки. По ним я не могу подтвердить приоритет одной редакции.")
            m["sources"]=pair
            return state,m,options
        if scope or part:
            return escalate("Не удалось установить приоритет документов по выбранному источнику.")
        return "clarify",message("agent","Укажите оба источника в формате «Название документа, п. 1.2» и, если известны, даты редакций. Тогда можно сверить их область действия. Без этого выбрать приоритет нельзя."),[]
    materials=initiation_materials(q,rows)
    if materials:
        return documented(materials["text"],materials["sources"],materials["table"])
    if routing.analytical(q) and rows:
        if not scope and not re.search(r"(?:по |во |из )?все[хм]? (?:четыр|регламент|документ)|четыр|нескольк|сравни|пересекаются|нового сотрудника|зависят от|устранения пробел|полноценного описания|предоставленных регламентах",q):
            return process_choice(rows,scope,"Для какого процесса составить перечень участников?")
        view=build_view(q,rows)
        if view:
            return documented(view["text"],view["sources"],view["table"])
    if not part and not section:
        alternatives=rework_examples(q,rows)
        if len(alternatives)>1:
            m=message("agent","Какой документ вам вернули и кто его вернул? Ниже пункты с разными маршрутами доработки.")
            m["sources"]=[reference(p,span) for p,span in alternatives]
            return "clarify",m,[part_choice(p) for p,_ in alternatives]
    if scope or len({p["doc"] for p in rows})==1:
        roles=role_evidence(q,rows)
        # Matching a role that coordinates signing does not establish signatory power.
        if roles and re.search(r"кто (?:отвечает|контролирует)|кто ответствен",q) and roles[0][0]>=.95 and not missing_condition(q,roles[0][1]["quote"]):
            _,p,duty,actor,span=roles[0]
            return documented(f"За {duty[:1].lower()+duty[1:]} отвечает {actor}.",[reference(p,span)])
    if routing.ambiguous(q) and len({p["doc"] for p in rows})>1 and not (scope or part):
        return process_choice(rows,scope,"Уточните дирекцию и процесс. В разных регламентах для этого действия могут быть назначены разные исполнители.",question)
    results = infer("rank", filtered, rows, (revision or {}).get("revision","empty"), part or scope)
    by_id = {p["id"]:p for p in rows}
    threshold = float(os.getenv("MATCH_MIN",".55"))
    margin = float(os.getenv("MATCH_MARGIN",".09"))
    top = results[0]["score"] if results else 0
    nearby = [by_id[r["id"]] for r in results if r["score"] >= max(threshold,top-margin)]
    if not nearby and not (has_work_context(question) or routing.working_question(q)) and not scope and not part:
        return conversational()
    compatible = [p for p in nearby if not missing_condition(question,p["quote"])]
    if compatible:
        nearby=compatible
    coverage = {r["id"]:r["coverage"] for r in results}
    docs = {p["doc"]:p["name"] for p in nearby}
    if not nearby and (scope or len({p["doc"] for p in rows})==1) and not routing.ambiguous(q):
        fact=actor_answer(question,filtered,rows)
        if fact:
            actor,p,span=fact
            return documented(actor+".",[reference(p,span)])
    if len(docs)>1:
        choices = [dict(id=d,label=n) for d,n in docs.items()]
        return "clarify",message("agent","В каком регламенте искать ответ?"),choices
    if len(nearby)>1:
        if len(nearby)<=8:
            return "clarify",message("agent","Какую ситуацию вы имеете в виду? Выберите пункт или опишите отличие своими словами."),[part_choice(p) for p in nearby]
        return "clarify",message("agent","Уточните операцию или этап процесса, чтобы выбрать нужный пункт."),[]
    if nearby:
        p = nearby[0]
        if missing_condition(question,p["quote"]):
            return "clarify",message("agent",f"В {p['ref']} нет подтверждения указанного условия. Уточните, при каких условиях выполняется операция."),[]
        options=deadline_options(p["quote"])
        if options and branch is None and not deadline_matches(question,options):
            choices=[dict(id=f"branch:{p['id']}:{i}",label="Для "+label)
                     for i,(label,_) in enumerate(options)]
            return "clarify",message("agent","Для какого случая нужен срок?"),choices
        if coverage[p["id"]] >= .9 and len(set(words(filtered)))>=2 and intent_supported(question,p["quote"]):
            answer=plain_answer(question,p["quote"],branch) or infer("answer",question,p["quote"])
            if answer:
                return "answered",message("agent",answer,source(p),"Совпадение по тексту"),[]
            return escalate()
        return "clarify",message("agent",f"Нашёл близкий пункт ({p['ref']}). Уточните действие, участника или этап процесса."),[]
    if rows and not section and (routing.ambiguous(q) or routing.generic_workflow(q)):
        return process_choice(rows,scope,"Для какой дирекции и какого этапа нужен ответ? Можно выбрать регламент или написать название процесса.",question)
    return escalate("В доступных пунктах не нашлось правила, которое подтверждает запрошенное действие и его условия.")


def escalate(reason="Однозначного ответа нет."):
    return "pending",message("agent",reason+" Запрос передан в службу качества."),[]


def ticket_view(t):
    return {**t, "messages":json.loads(t["messages"]), "choices":json.loads(t["choices"])}


def save_ticket(db,t,state,msg,choices):
    t.update(state=state, choices=choices, updated=int(time.time()))
    t["messages"].append(msg)
    db.run("UPDATE tickets SET state=?,messages=?,choices=?,rating=?,updated=? WHERE id=?",
           (state,json.dumps(t["messages"],ensure_ascii=False),json.dumps(choices),t["rating"],t["updated"],t["id"]))
    return t


def ask(db,uid,q):
    outcome=decide(db,q)
    if outcome[0] in ("off_topic","info"):
        return dict(id=None, question=q, state=outcome[0], messages=[message("user",q),outcome[1]],
                    choices=[],rating="",updated=int(time.time()))
    tid = key()
    db.run("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?)",
           (tid,uid,q,"new","[]","[]","",int(time.time())))
    t = ticket_view(db.one("SELECT * FROM tickets WHERE id=?",(tid,)))
    t["messages"].append(message("user",q))
    return save_ticket(db,t,*outcome)
