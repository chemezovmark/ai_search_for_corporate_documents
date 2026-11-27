"""Cross-document views built from the current indexed headings and attributed clauses."""
import re
from collections import defaultdict
from controller.language import clean_clause


def reference(p, excerpt=None):
    snap={k:p[k] for k in ("id","doc","name","ref","quote")}
    if excerpt:
        snap["excerpt"]=excerpt
    return snap


def group_by_doc(rows):
    docs=defaultdict(list)
    for row in rows:
        docs[row["doc"]].append(row)
    return docs


def sections(rows):
    seen=set()
    for p in rows:
        h=p["heading"]
        if re.match(r"^\d+\.\s",h) and h not in seen:
            seen.add(h)
            yield p


def section_title(p):
    return re.sub(r"^\d+\.\s*","",p["heading"])


class View:
    def __init__(self,columns):
        self.columns=columns
        self.rows=[]
        self.sources=[]

    def cite(self,p):
        for i,s in enumerate(self.sources,1):
            if s["id"]==p["id"]:
                return f"[{i}]"
        self.sources.append(reference(p))
        return f"[{len(self.sources)}]"

    def content(self,text):
        if self.rows:
            return dict(text=text,table={"columns":self.columns,"rows":self.rows},sources=self.sources)
        return None


PHASES = {
    "Расчёт или оценка":r"расч[её]т|оценк",
    "Согласование":r"согласован",
    "Планирование":r"планирован|базов\w+ план",
    "Формирование команды":r"формирование команд|назначение руководител",
    "Исполнение и контроль":r"исполнени|мониторинг|выполнение работ",
    "Приёмка":r"при[её]мк",
    "Закрытие":r"закрытие проект|подведение итог",
}
ACTOR=re.compile(r"^(?:Далее |Затем )?((?:(?-i:РП|АП|АМ|СС|ГИП|ПА|SS|TPS|TSS|BDM|PM|AM)(?:/(?-i:РП|АП|АМ|SS|TPS|ГИП))?|"
                 r"(?:Координатор|Архитектор|Администратор|Руководитель|Менеджер|Исполнитель|Бухгалтер|Директор)"
                 r"(?: (?:департамента|подразделения|ресурсов|проекта|пресейла))?))\s+"
                 r"((?:самостоятельно )?(?:формирует|созда[её]т|подписывает|направляет|проверяет|назначает|"
                 r"согласовывает|проводит|отправляет|контролирует|выполняет|готовит|запрашивает|"
                 r"валидирует|вносит|переда[её]т|анализирует|получает|определяет)\b[^.!?\n]{4,240}[.!])",re.I)


def build_view(question,rows):
    q=question.casefold()
    docs=group_by_doc(rows)
    if not docs:
        return None
    if re.search(r"устранения пробел|полноценного описания",q):
        v=View(["Раздел","Что уточнить у службы качества","Основание"])
        for parts in docs.values():
            for first in sections(parts):
                body=" ".join(p["quote"] for p in parts if p["heading"]==first["heading"])
                checks=[(r"срок|дн(ей|я)|час|недел","Есть ли установленный срок для этого этапа?"),
                        (r"замещ|в отсутствие|на время отсутствия","Кто выполняет действие при отсутствии основного исполнителя?")]
                absent=[ask for pattern,ask in checks if not re.search(pattern,body,re.I)]
                if absent:
                    v.rows.append([first["name"]+" · "+first["heading"]," ".join(absent),v.cite(first)])
                    break
        return v.content("В выбранных разделах я не нашла явного указания по перечисленным вопросам. Это вопросы для проверки: ответ может находиться в другом разделе или документе.")
    if re.search(r"какие сведения.{1,170}содержатся",q):
        subjects=re.search(r"сведения о (.+?) (?:содержатся|имеются)",q)
        if subjects:
            v=View(["Тема","Что удалось найти"])
            for item in re.split(r",| и ",subjects[1]):
                item=item.strip()
                focus=re.findall(r"[а-яё]{4,}",item)
                if not focus:
                    continue
                anchor=max(focus,key=len)[:6] if len(focus)>1 else focus[0][:6]
                specific=[w for w in focus if not w.startswith(("корпоративн","оформлен","получен","поряд","определ"))]
                if specific:
                    anchor=max(specific,key=len)[:6]
                examples=[]
                for p in rows:
                    span=next((s for s in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])) if anchor in s.lower()),None)
                    if span:
                        examples.append(span+" "+v.cite(p))
                    if len(examples)==2:
                        break
                v.rows.append([item,"\n".join(examples) or "Прямого упоминания по теме не найдено."])
            if v.sources:
                return v.content("Вот что говорится в самих пунктах. Отдельное упоминание не устанавливает общий кадровый порядок.")
            return None
    if re.search(r"пересека|дублиру",q):
        from neural.retrieval import tokens
        actions=defaultdict(dict)
        for p in rows:
            for sentence in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])):
                actor=ACTOR.fullmatch(sentence)
                if not actor or not actor[1][0].isupper():
                    continue
                verb=actor[2].split()[0].casefold()
                objects=set(tokens(actor[2])) & {"договор","заявк","расчет","план","ткп","смет","срок","отчет","риск"}
                for obj in objects:
                    actions[(verb,obj)].setdefault(p["doc"],(p,sentence))
        v=View(["Регламент","Действие с общим объектом","Пункт"])
        groups=sorted(actions.values(),key=len,reverse=True)
        used=set()
        for hits in groups:
            if len(hits)<2 or any(p["id"] in used for p,_ in hits.values()):
                continue
            for p,sentence in hits.values():
                used.add(p["id"])
                v.rows.append([p["name"],sentence,v.cite(p)])
            if len(v.rows)>=12:
                break
        return v.content("В нескольких регламентах участники выполняют сходные действия с одним объектом. В таблице приведены сами действия и их исполнители. Совпадение формулировок само по себе не устанавливает двойную ответственность.")
    if re.search(r"участник|ответственн|должностн|обязанност|исполнител",q):
        # Extract explicit subject-action pairs; infer no participant from a mere mention.
        roles=defaultdict(dict)
        for p in rows:
            for sentence in re.split(r"(?<=[.!?])\s+|\n",clean_clause(p["quote"])):
                m=ACTOR.match(sentence)
                if m and (m[1].isupper() or m[1].casefold().split()[0] in
                          {"координатор","архитектор","администратор","руководитель","менеджер","исполнитель","бухгалтер","директор"}):
                    roles[m[1].casefold()].setdefault(p["doc"],(m[1],m[2],p))
        shared=bool(re.search(r"сразу|пересека|нескольк",q))
        v=View(["Участник","Регламент","Пример обязанности","Пункт"])
        for role in sorted(roles,key=lambda r:(-len(roles[r]),r)):
            cases=roles[role]
            if shared and len(cases)<2:
                continue
            for name,action,p in cases.values():
                v.rows.append([name,p["name"],action,v.cite(p)])
        return v.content("Вот участники, для которых в тексте прямо названо действие. По каждой роли приведён один пример на регламент. Это выборка для сверки, полнота перечня должностей требует проверки.")
    if re.search(r"завис|предшеств",q):
        v=View(["Регламент","Явно указанная последовательность","Пункт"])
        for parts in docs.values():
            for p in parts:
                text=clean_clause(p["quote"])
                m=re.match(r"(После [^.!?\n]{12,260}[.!])",text)
                if m:
                    v.rows.append([p["name"],m[1],v.cite(p)])
                    break
        return v.content("В этих пунктах прямо указано, что одно действие выполняется после другого. Они подтверждают только перечисленные переходы.")
    if re.search(r"сравни|общие|общих|сопостав",q) and len(docs)>1:
        v=View(["Этап","Где он выделен отдельным разделом"])
        for phase,pattern in PHASES.items():
            hits=[]
            for parts in docs.values():
                p=next((p for p in sections(parts) if re.search(pattern,p["heading"],re.I)),None)
                if p:
                    hits.append(p)
            if len(hits)>1:
                v.rows.append([phase,"\n".join(p["name"]+" · "+p["heading"]+" "+v.cite(p) for p in hits)])
        return v.content("В таблице показаны этапы, которые встречаются в нескольких регламентах. Названия разделов и их место в каждом процессе приведены рядом. Состав и порядок этапов зависят от дирекции.")
    if "нового сотрудника" in q:
        v=View(["Какой процесс вы начинаете","Первое действие или условие из регламента","Пункт"])
        for parts in docs.values():
            first=next(sections(parts),None)
            if first:
                text=clean_clause(first["quote"]).splitlines()[0]
                v.rows.append([first["name"]+" · "+first["heading"],text,v.cite(first)])
        return v.content("1. Определите дирекцию и стадию: пресейл или реализация проекта.\n2. Найдите свой процесс в таблице и проверьте, выполнено ли указанное условие или действие.\n3. Откройте пункт и проверьте исполнителя и дальнейшие шаги именно в этом регламенте.\nТребует уточнения: какая дирекция ведёт ваш проект и кто назначен на роль по конкретной сделке.")
    v=View(["Регламент","Разделы в порядке документа"])
    for parts in docs.values():
        headings=list(sections(parts))
        if headings:
            if "нового сотрудника" in q and len(headings)>4:
                headings=[headings[0],headings[1],headings[len(headings)//2],headings[-1]]
            v.rows.append([parts[0]["name"],"\n".join(p["heading"]+" "+v.cite(p) for p in headings)])
    return v.content("Сначала выберите регламент своей дирекции. Используйте перечисленные разделы как ориентиры по ходу работы. Для конкретного действия откройте соответствующий пункт. Порядок переноса требований между дирекциями требует отдельного подтверждения.")


def conflict_pair(question,rows):
    """Resolve named document/pункт pairs only when the user supplied both."""
    docs=group_by_doc(rows)
    found=[]
    for parts in docs.values():
        name=parts[0]["name"].rsplit(".",1)[0]
        pattern=re.escape(name)+r"(?:\.docx|\.txt|\.pdf)?[»\"\s,;:–—-]*(?:пункт|п\.)\s*(\d+(?:\.\d+)+)"
        match=re.search(pattern,question,re.I)
        if match:
            part=next((p for p in parts if p["ref"]=="п. "+match[1]),None)
            if part:
                found.append(reference(part))
    return found if len(found)>=2 else []


def initiation_materials(question,rows):
    """Read labelled attachment lists (including DOCX tables) from relevant sections."""
    q=question.casefold()
    if not (re.search(r"документ|материал|приложени",q) and re.search(r"запуск|старт|инициац|начал",q)
            and re.search(r"проект",q) and re.search(r"каки|перечень|список|комплект",q)):
        return None
    v=View(["Регламент","Что собрать","Пункт"])
    for p in rows:
        if not re.search(r"инициац|старт проект|начал.{0,15}проект",p["heading"],re.I):
            continue
        lines=clean_clause(p["quote"]).splitlines()
        if len(lines)<2 or not re.search(r"прикладыва|вкладыва|приложить|прилага",lines[0],re.I):
            continue
        if "|" in lines[1]:
            entries=lines[1:]
            content="\n".join(entries)
        else:
            content="\n".join(lines[1:])
        v.rows.append([p["name"],lines[0]+"\n"+content,v.cite(p)])
    return v.content("Комплект зависит от дирекции. Ниже — перечни приложений из разделов о запуске проекта. В карточках с таблицей сохранено разделение на обязательные материалы и материалы при наличии.")
