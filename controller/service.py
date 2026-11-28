import json
import os
import re
import time
from controller.language import GUIDE, PERSONAL, deadline_matches, deadline_options, clean_clause, conversation_text, has_work_context, missing_condition, plain_answer
from controller.errors import field, require
from controller.query import corpus_shorthand, expand_shorthand, ignore_words, query_text, replace_abbreviation
from controller import routing
from controller.analysis import build_view, conflict_pair, initiation_materials, reference, sections, section_title
from controller.evidence import actor_answer, handoff_focus, handoff_options, role_evidence, rework_examples
from knowledge.store import key
from neural.api import infer
from neural.search import stems, words
from neural.retrieval import ClauseContext, tokens
from controller.clusters import approved, normalized

SOURCE_SQL = """SELECT p.id,p.doc,p.ordinal,p.ref,p.heading,p.quote,p.tags,p.vector,d.name,d.tags AS doc_tags
                FROM parts p JOIN docs d ON p.doc=d.id"""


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


def process_choice(rows,scope,question,query="",candidates=None):
    available={p["doc"]:p["name"] for p in rows}
    if not scope:
        facts=role_evidence(query,rows if candidates is None else candidates)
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


def handoff_reply(options, confirmed):
    if len(options) == 1 and confirmed:
        option = options[0]
        refs = "1, 2" if len(option.citations) > 1 else "1"
        text = f"На этапе «{option.stage}» за передачу документов отвечает {option.actor} [{refs}]."
        for index, citation in enumerate(option.citations[1:], 2):
            text += f" {citation['excerpt']} [{index}]"
        return documented(text, option.citations)

    lines, sources, choices = [], [], []
    for option in options[:3]:
        p = option.part
        label = f"{option.stage} · {p['name'].rsplit('.', 1)[0]}"
        # Cite the neighboring clause too if it supplies the full role name.
        start = len(sources) + 1
        sources.extend(option.citations[:2])
        refs = ", ".join(str(i) for i in range(start, len(sources) + 1))
        lines.append(f"Если речь об этапе «{option.stage}», за передачу документов отвечает {option.actor} [{refs}].")
        choices.append(dict(id="part:" + p["id"], label=label + " · " + p["ref"]))
    lines.append("Выберите подходящий переход или напишите, с какого этапа и на какой передают документы.")
    reply = message("agent", "\n".join(lines))
    reply["sources"] = sources
    return "clarify", reply, choices


def decide(db, question, scope=None, part=None, branch=None, section=None):
    question, welcome = conversation_text(question)
    if welcome:
        return conversational(welcome)
    faq = approved(db, question, scope)
    if faq:
        answer=faq["answer"]
        if normalized(answer)==normalized(faq["quote"]):
            answer=plain_answer(question,faq["quote"]) or infer("answer",question,faq["quote"])
        if answer:
            return "reviewed", message("agent",answer,source(faq),faq["quality"]), []
        # Existing approved records can contain only an unedited source quotation.
        return escalate()
    expanded=expand_shorthand(question)
    q=expanded.casefold().replace("ё","е")
    help_text=routing.service_help(q)
    if help_text:
        return "info",message("agent",help_text,level="Справка сервиса"),[]
    if routing.instructions_without_evidence(q):
        return "info",message("agent","Я могу подтвердить исполнителя, срок или разрешение по пункту регламента либо по проверенному ответу службы качества. Укажите процесс и действие, которое хотите проверить.",level="Правила ответа"),[]
    ignored = set(ignore_words(db))
    filtered = query_text(expanded, ignored)
    if not words(filtered):
        return conversational()
    revision = db.one("SELECT revision FROM corpus WHERE id=1")
    rows = db.rows(SOURCE_SQL + (" WHERE p.doc=?" if scope else "") + " ORDER BY d.name,p.ordinal",
                   (scope,) if scope else ())
    if section:
        rows=[p for p in rows if p["heading"]==section]
    context_rows = rows
    if part:
        rows = [row for row in rows if row["id"]==part]
    for row in rows:
        row["vector"] = json.loads(row["vector"])
    # A literal topic from a document is a lookup, including table cell values
    # outside the vocabulary of the original regulations.
    phrase = normalized(question)
    if len(words(phrase)) >= 2 and not re.search(r"\b(?:как|кто|когда|почему|можно|каки[ех]|сколько|какой|где|ли)\b", phrase):
        literal = [p for p in rows if " " + phrase + " " in " " + normalized(p["quote"]) + " "]
        if literal:
            documents = {p["doc"]: p["name"] for p in literal}
            if len(documents) > 1:
                return "clarify", message("agent", "В каком документе показать совпадение?"), [
                    dict(id=d, label=n) for d, n in documents.items()]
            return documented("Фраза найдена в документе «" + literal[0]["name"] + "».",
                              [source(p) for p in literal[:3]], level="Совпадение по тексту")
    if PERSONAL.search(question) and not has_work_context(question):
        return conversational()
    expanded, ambiguity = corpus_shorthand(expanded, rows, ignored)
    if ambiguity:
        start, end, alternatives = ambiguity
        short = expanded[start:end]
        choices = [dict(id=f"abbr:{start}:{end}:{i}", label=word)
                   for i, word in enumerate(alternatives[:8])]
        return "clarify", message("agent", f"Какое слово означает «{short}» в вашем вопросе? Выберите вариант или напишите вопрос полностью."), choices
    q = expanded.casefold().replace("ё", "е")
    filtered = query_text(expanded, ignored)
    focus = handoff_focus(q)
    missing=routing.absent_subject(q,rows)
    if missing:
        return escalate(missing)
    results=None
    cache_scope=json.dumps([part, scope, section])
    corpus_revision=(revision or {}).get("revision","empty")
    by_id = {p["id"]:p for p in rows}
    if focus is not None and rows and not routing.conflict(q) and not routing.analytical(q):
        results=infer("rank", filtered, rows, corpus_revision, cache_scope)
        candidates=[by_id[r["id"]] for r in results]
        options=handoff_options(candidates, ClauseContext(context_rows), focus, q)
        if options:
            stage_terms = set(tokens(options[0].stage)) - {"проект", "этап", "запрос"}
            return handoff_reply(options, part or section or stage_terms.intersection(focus))
    if rows:
        reasoning=infer("research",question,filtered,rows) if branch is None and infer("model") else None
        if reasoning:
            action=reasoning["action"]
            if action=="answer":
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
    if results is None:
        results = infer("rank", filtered, rows, corpus_revision, cache_scope)
    threshold = float(os.getenv("MATCH_MIN",".55"))
    margin = float(os.getenv("MATCH_MARGIN",".09"))
    top = results[0]["score"] if results else 0
    nearby = [by_id[r["id"]] for r in results if r["score"] >= max(threshold,top-margin)]
    if routing.ambiguous(q) and len({p["doc"] for p in rows})>1 and not (scope or part):
        return process_choice(rows,scope,"Уточните дирекцию и процесс. В разных регламентах для этого действия могут быть назначены разные исполнители.",expanded,candidates=nearby)
    if not nearby and not (has_work_context(question) or routing.working_question(q)) and not scope and not part:
        return conversational()
    compatible = [p for p in nearby if not missing_condition(question,p["quote"])]
    if compatible:
        nearby=compatible
    coverage = {r["id"]:r["coverage"] for r in results}
    docs = {p["doc"]:p["name"] for p in nearby}
    if not nearby and (scope or len({p["doc"] for p in rows})==1) and not routing.ambiguous(q):
        fact=actor_answer(expanded,filtered,rows)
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
            answer=plain_answer(expanded,p["quote"],branch) or infer("answer",question,p["quote"])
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


def append_answer(t,state,msg,choices):
    t.update(state=state, choices=choices, updated=int(time.time()))
    t["messages"].append(msg)
    return t


def save_ticket(db,t,state,msg,choices):
    return persist_draft(db,append_answer(t,state,msg,choices),create=False)


def draft_reply(db,t,data):
    choice=data.get("choice")
    opts={c["id"]:c["label"] for c in t["choices"]}
    require(not choice or choice in opts)
    q=opts[choice] if choice else field(data,"text",1000)
    clean,smalltalk=conversation_text(q)
    if not choice and (smalltalk or t["state"]=="pending" and PERSONAL.search(clean) and not has_work_context(clean)):
        t["notice"]=smalltalk or "Здесь обсуждаем рабочие регламенты. Уточните вопрос по текущему обращению."
        return t
    choice=choice or resolve_choice(q,t["choices"])
    previous=next((m for m in reversed(t["messages"]) if "search_query" in m),{})
    search=previous.get("search_query",t["question"])
    scope=previous.get("scope")
    section=previous.get("section")
    selected=None
    branch=None
    if not choice and t["state"] in ("answered","reviewed"):
        # Treat a new full question independently. A short follow-up about an
        # estimate can reuse the *current* version of the previous source.
        search=re.sub(r"^а\s+","",clean,flags=re.I)
        scope=None
        section=None
        last=next((m["source"] for m in reversed(t["messages"]) if m.get("source")),None)
        live=db.one("SELECT quote FROM parts WHERE id=?",(last["id"],)) if last else None
        options=deadline_options(live["quote"]) if live else []
        matches=deadline_matches(search,options) if options else []
        if len(matches)==1 and re.fullmatch(r"(?:для )?[а-яё -]{2,45}[?!.]*",search,re.I):
            label=options[matches[0]][0]
            if stems(search)<=stems(label):
                search="Срок для "+label
                scope,selected,branch=last["doc"],last["id"],matches[0]
    elif choice and choice.startswith("abbr:"):
        _, start, end, _ = choice.split(":")
        base = expand_shorthand(conversation_text(search)[0])
        search = replace_abbreviation(base, int(start), int(end), opts[choice])
    elif choice and choice.startswith("section:"):
        target=db.one("SELECT doc,heading FROM parts WHERE id=?",(choice[8:],))
        require(target,"Раздел изменился. Откройте новый поиск.",409)
        section,scope=target["heading"],target["doc"]
    elif choice and choice.startswith("part:"):
        selected=choice[5:]
    elif choice and choice.startswith("branch:"):
        _,selected,position=choice.split(":")
        branch=int(position)
    elif choice:
        scope=choice
        section=None
    elif re.match(r"^(кто|как|сколько|каков|когда|можно|каки|како|где|почему)",clean,re.I):
        search=clean
    else:
        search=search+" "+clean
    if t["state"]=="pending":
        t["messages"].append(message("user",q))
        return append_answer(t,*escalate())
    outcome=decide(db,search,scope,selected,branch,section)
    if outcome[0] in ("off_topic","info"):
        t["notice"]=outcome[1]["text"]
        return t
    if t["state"] in ("reviewed","answered"):
        t["rating"]=""
    t["messages"].append(dict(message("user",q),search_query=search,scope=scope,section=section))
    turns=0
    for item in reversed(t["messages"]):
        if item.get("source"):
            break
        if item["role"]=="user":
            turns+=1
    if outcome[0]=="clarify" and turns>=4:
        outcome=escalate()
    return append_answer(t,*outcome)


def draft_question(db,uid,q,scope=None):
    state,msg,choices=decide(db,q,scope)
    first=message("user",q)
    if scope:
        first.update(scope=scope,search_query=q)
    return dict(id=None if state in ("off_topic","info") else key(),uid=uid,question=q,state=state,
                messages=[first,msg],choices=choices,rating="",updated=int(time.time()))


def persist_draft(db,t,*,create):
    if not t["id"] or "notice" in t:
        return t
    messages=json.dumps(t["messages"],ensure_ascii=False)
    choices=json.dumps(t["choices"],ensure_ascii=False)
    if create:
        db.run("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?)",
               (t["id"],t["uid"],t["question"],t["state"],messages,choices,t["rating"],t["updated"]))
        db.log(t["uid"],"create ticket",t["id"])
    else:
        db.run("UPDATE tickets SET state=?,messages=?,choices=?,rating=?,updated=? WHERE id=?",
               (t["state"],messages,choices,t["rating"],t["updated"],t["id"]))
    return t


def ask(db,uid,q):
    """Run a search inside the caller's transaction for offline evaluations."""
    return persist_draft(db,draft_question(db,uid,q),create=True)
