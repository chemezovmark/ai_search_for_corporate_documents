"""Russian chat routing and source-bound answer wording for the offline service."""
import re

from neural.search import stems

SOCIAL = re.compile(
    r"^(?:(?:доброе утро|добрый (?:день|вечер)|доброго дня|здравствуй(?:те)?|"
    r"привет(?:ик)?|доброй ночи|как (?:у тебя |у вас )?дела|как жизнь|как ты|"
    r"спасибо(?: большое)?|благодарю|пока(?=[.!?]*$)|до свидания|салют|хай|hello|hi)"
    r"\b[\s,.:;!?—–-]*)+", re.I)
COURTESY = re.compile(r"^(?:(?:подскажите|скажите|пожалуйста|коллеги)\b[\s,.:;!?—–-]*)+",re.I)
PERSONAL = re.compile(r"\b(?:погод\w*|анекдот\w*|футбол\w*|гороскоп\w*|рецепт\w*|шутк\w*|кино|фильм\w*|стихотворени\w*|пицц\w*)\b",re.I)
WORK = re.compile(r"\b(?:регламент\w*|договор\w*|проек[тч]\w*|пресейл\w*|заяв\w*|"
                  r"соглас\w*|заказчик\w*|лицензи\w*|оплат\w*|ответствен\w*|"
                  r"сотрудник\w*|приказ\w*|отпуск\w*|командиров\w*|компани\w*|"
                  r"возврат\w*|служебн\w*|закуп\w*|постав\w*|рабоч\w*|оформ\w*|"
                  r"подпис\w*|процесс\w*|подразделени\w*|акт\w*|рп|crm|ам|ss|tps)\b",re.I)
GUIDE = "Я помогаю с рабочими регламентами. О каком процессе хотите спросить?"


def conversation_text(raw):
    """Return the substantive question and an optional conversational reply."""
    text = raw.strip()
    stripped = SOCIAL.sub("", text).strip()
    if not stripped and stripped != text:
        greeting = "Здравствуйте! " if re.match(r"привет|здравств|добр|салют|хай|hi|hello",text,re.I) else ""
        return "",greeting + GUIDE
    rest = COURTESY.sub("", stripped).strip()
    if not re.search(r"[а-яёa-z0-9]", rest, re.I):
        return "",GUIDE
    return stripped, None


def has_work_context(text):
    return bool(WORK.search(text))


def clean_clause(body):
    return re.sub(r"^\s*\d+(?:\.\d+)*\.\s+", "", body).strip()


# Only meaning-preserving rewrites. Keep conditions, negations, amounts and exceptions.
REWRITES = [
    (r"должен оформляться", "нужно оформить"),
    (r"заявка должна быть инициирована", "заявку нужно подать"),
    (r"в случае отсутствия", "если нет"),
    (r"в случае необходимости", "при необходимости"),
    (r"при наличии возможности", "если есть возможность"),
    (r"по истечении", "после"),
    (r"в момент появления", "при появлении"),
    (r"в целях", "для"),
    (r"в период с", "с"),
    (r"запрещается", "нельзя"),
    (r"не допускается", "нельзя"),
    (r"осуществляет проверку", "проверяет"),
    (r"проводит проверку", "проверяет"),
    (r"осуществляет подготовку", "готовит"),
    (r"производит оплату", "оплачивает"),
    (r"необходимо", "нужно"),
    (r"посредством", "с помощью"),
    (r"самостоятельно валидирует", "сам проверяет"),
    (r"валидирует", "проверяет"),
]
SIMPLE_ACTOR = re.compile(
    r"^([А-ЯЁA-Z][\w-]*(?:\s+[\w-]+){0,4}?)\s+"
    r"(подписывает|назначает|оформляет|проверяет|созда[её]т|"
    r"согласовывает|утверждает|принимает|отправляет|готовит|направляет)\s+"
    r"([^.!?;:\n]+)[.!]?$")


def deadline_options(text):
    lines = clean_clause(text).splitlines()
    if len(lines) < 3 or not re.search(r"срок",lines[0],re.I):
        return []
    items=[re.fullmatch(r"для (.+?)\s*[–—-]\s*(\d+[^;.!]+)[;.!]?",line,re.I)
           for line in lines[1:]]
    if not all(items):
        return []
    return [(m[1],m[2].strip()) for m in items]


def deadline_matches(question, options):
    groups = [stems(label) for label,_ in options]
    common = set.intersection(*groups)
    return [i for i,g in enumerate(groups) if (g-common) & stems(question)]


def plain_answer(question, quote, branch=None):
    """Produce a short direct response if it can be expressed without dropping a condition."""
    original = clean_clause(quote)
    q = question.casefold()
    if re.search(r"кто (?:должен |вправе |может )?подпис",q) and re.search(r"за .{0,180}подписание.{0,100}отвечает",original,re.I):
        return None
    text = original
    for pattern, replacement in REWRITES:
        text = re.sub(r"\b"+pattern+r"\b",replacement,text,flags=re.I)
    text = text[:1].upper()+text[1:]
    # In a single unconditional S-V-O statement, the subject alone answers “кто?”.
    actor = SIMPLE_ACTOR.fullmatch(text)
    if actor and re.search(r"\bкто\b",q) and not re.search(
            r"\b(не|ни|если|при|кроме|только|после|до|когда|и|или|без|затем|для|по|разрешен\w*)\b|[,()]",text,re.I):
        return actor[1]+"."
    deadline=re.fullmatch(r"Запрос (\w+) нужно оформить строго до начала процесса согласования договора с заказчиком\.",text,re.I)
    if deadline:
        return f"Запросите {deadline[1]} до того, как начнут согласовывать договор с заказчиком."
    # Answer a deadline question directly, keeping the modal force of the rule.
    time = re.fullmatch(r".+?\b(?:нужно оформить|оформляют) (строго )?(до|после) (.+)[.]",text,re.I)
    if time and re.search(r"когда|срок",q) and not re.search(r"[,;:\n]|[.!?]\s",text):
        return (time[1] or "").capitalize() + (time[2].lower() if time[1] else time[2].capitalize())+" "+time[3]+"."
    options = deadline_options(original)
    lines = text.splitlines()
    if options:
        matches=deadline_matches(q,options)
        index=branch if branch is not None else matches[0] if len(matches)==1 else None
        if index is not None and 0<=index<len(options):
            label,days=options[index]
            qualifier="Рекомендуемый срок" if "рекомендуем" in lines[0].lower() else "Срок"
            return f"{qualifier} для {label} — {days}."
    if re.search(r"\bкто\b",q):
        responsible=re.search(r"^(?:За (.+?) отвечает|Назначение выполняет) ([^.,;:]+)\.$",original)
        if responsible:
            return responsible[2]+"."
        spec=re.fullmatch(r"Для (.+?) ([А-ЯЁA-Z]{2,}) (созда[её]т) (.+)\.",original)
        if spec:
            return f"{spec[2]}. Это нужно для {spec[1]}."
    # A long clause can include unrelated notes. Keep all the facts in the matched
    # lead sentence; select it only when the entire question is covered there.
    first=re.split(r"(?<=[.!?])\s+",text,maxsplit=1)[0]
    actor=SIMPLE_ACTOR.fullmatch(first)
    if actor and first!=text and re.search(r"\bкто\b",q) and stems(q)<=stems(first):
        if re.fullmatch(r"[А-ЯЁA-Z]{2,}",actor[1]) and not re.search(r"если|только|кроме|при |до |после ",first,re.I):
            return actor[1]+"."
    if len(lines)>1 and text!=original and ":" in lines[0] and stems(q)<=stems(lines[0]) and "Важно:" in text:
        main=text.split("Важно:",1)[0].strip()
        if len(main)<350:
            return " ".join(main.splitlines())
    directed=re.fullmatch(r"Заявку на (.+?) направляют ([^.;]+)\.",original)
    if directed:
        return f"Направьте заявку на {directed[1]} {directed[2]}."
    if text != original and len(text)<=650:
        return text
    # For "когда" and "кто" that already have a concise answer in a single sentence,
    # move the qualifier/subject into answer position without changing the underlying rule.
    actor=SIMPLE_ACTOR.fullmatch(text)
    if actor and not re.search(r"[,;]|\bне\b|\b(лишь|только|даже)\b",text,re.I):
        obj=actor[3]
        # Active to subject-final order only for an unambiguous inanimate object.
        if re.match(r"(?:акт|заявку|запрос|договор|отч[её]т|карточку|документ|смету)\b",obj,re.I):
            subj=actor[1] if actor[1].isupper() else actor[1][:1].lower()+actor[1][1:]
            return obj[:1].upper()+obj[1:]+" "+actor[2]+" "+subj+"."
    return None


def missing_condition(question, quote):
    """Require explicit evidence for a requested business condition before answering."""
    q = question.casefold().replace("ё","е")
    body = quote.casefold().replace("ё","е")
    for term in ("до","после","без","кроме","только","не"):
        if re.search(r"\b"+term+r"\b",q) and not re.search(r"\b"+term+r"\b",body):
            return True
    values = re.findall(r"\b\d+(?:[.,]\d+)?\b",q)
    return any(v not in re.findall(r"\b\d+(?:[.,]\d+)?\b",clean_clause(body)) for v in values)
