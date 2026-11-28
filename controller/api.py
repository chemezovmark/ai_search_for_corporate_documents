import base64
import io
import json
import logging
import os
import re
import secrets
import sys
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs

from controller import jobs
from controller.errors import Error, require, field, error_details
from controller.auth import password, verify
from controller.query import PROTECTED, ignore_words
from controller.language import plain_answer
from neural.api import infer
from controller.clusters import aliases_by_faq, similar_questions
from controller.service import escalate, message, normalized, save_ticket, source, ticket_view
from knowledge.store import digest, index, invalidate, key, transaction

ROOT = Path(__file__).resolve().parent.parent
logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(message)s")


def role(user,*allowed):
    require(user["role"] in allowed,"Недостаточно прав.",403)


def authenticate(db,token):
    u=db.one("""SELECT u.id,u.role,u.login FROM tokens t JOIN users u ON u.id=t.uid
                WHERE t.id=? AND expires>? AND active=1""",(digest(token),int(time.time())))
    require(u,"Войдите в систему.",401)
    return u


def dispatch(db,method,path,data,token,query):
    if path=="login" and method=="POST":
        u=db.one("SELECT * FROM users WHERE login=?",(field(data,"login",120),))
        require(u and u["active"] and verify(field(data,"password",256),u["password"]),
                "Проверьте логин и пароль.",401)
        tok=secrets.token_urlsafe(32)
        db.run("DELETE FROM tokens WHERE expires<=?",(int(time.time()),))
        db.run("INSERT INTO tokens VALUES (?,?,?)",(digest(tok),u["id"],int(time.time())+28800))
        db.log(u["id"],"login",u["id"])
        return dict(token=tok,role=u["role"],login=u["login"])
    u=authenticate(db,token)
    uid=u["id"]
    route,_,obj=path.partition("/")
    if method!="GET" and (obj or route not in ("tickets","users","faq","documents")):
        db.log(uid,method+" "+route,obj.split("/")[0] or uid)
    if path=="me" and method=="GET":
        return {**u,"answer_model":infer("model")}
    if path=="ignore-words":
        role(u,"admin")
        if method=="GET":
            return {"words":ignore_words(db)}
        if method in ("POST","DELETE"):
            word=field(data,"word",64).casefold().replace("ё","е")
            require(re.fullmatch(r"[a-zа-я]+",word),"Введите одно слово.")
            require(word not in PROTECTED,"Это слово задаёт смысл условия или вопроса.")
            invalidate(db)
            if method=="POST":
                db.run("INSERT INTO ignore_words VALUES (?) ON CONFLICT(word) DO NOTHING",(word,))
            else:
                db.run("DELETE FROM ignore_words WHERE word=?",(word,))
            return {"words":ignore_words(db)}
    if path=="logout" and method=="POST":
        db.run("DELETE FROM tokens WHERE id=?",(digest(token),))
        return {}
    if route=="users":
        role(u,"admin")
        if method=="GET" and not obj:
            return db.rows("SELECT id,login,role,active FROM users ORDER BY login")
        r=data.get("role")
        require(r in ("employee","support"),"Выберите роль.")
        if method=="POST" and not obj:
            login=field(data,"login",120)
            pw=field(data,"password",256)
            require(len(pw)>=10,"Пароль должен содержать минимум 10 символов.")
            new_id=key()
            db.run("INSERT INTO users VALUES (?,?,?,?,1)",(new_id,login,password(pw),r))
            db.log(uid,"create user",new_id)
            return {}
        if method=="PATCH" and obj:
            require(type(data.get("active")) is bool)
            require(db.run("UPDATE users SET role=?,active=? WHERE id=? AND role<>'admin'",
                           (r,int(data["active"]),obj)).rowcount,"Учётная запись недоступна.",404)
            db.run("DELETE FROM tokens WHERE uid=?",(obj,))
            return {}
    if path=="stats" and method=="GET":
        role(u,"admin")
        return {t:db.one("SELECT COUNT(*) AS n FROM "+t)["n"] for t in
                ("users","docs","parts","tickets","faq")} | dict(requests_hour=db.one(
                    "SELECT COUNT(*) AS n FROM audit WHERE action='create ticket' AND ts>=?",
                    (int(time.time())-3600,))["n"], states=db.rows(
                    "SELECT state,COUNT(*) AS n FROM tickets GROUP BY state"))
    if path=="audit" and method=="GET":
        role(u,"admin")
        return db.rows("SELECT * FROM audit WHERE ts>=? ORDER BY ts DESC LIMIT 500",
                       (int(time.time())-86400*int(os.getenv("AUDIT_DAYS","90")),))
    if route=="tickets":
        role(u,"employee","support")
        if not obj and method=="GET":
            sql="SELECT id,question,state,rating,updated FROM tickets"
            return db.rows(sql+(" WHERE uid=?" if u["role"]=="employee" else "")+" ORDER BY updated DESC",
                           (uid,) if u["role"]=="employee" else ())
        if method=="GET" and obj.endswith("/similar"):
            role(u,"support")
            ticket=db.one("SELECT question FROM tickets WHERE id=?",(obj.split("/")[0],))
            require(ticket,"Обращение не найдено.",404)
            return similar_questions(ticket["question"],pending_candidates(db,obj.split("/")[0]))
        t=db.one("SELECT * FROM tickets WHERE id=?"+(" FOR UPDATE" if db.pg and method!="GET" else ""),(obj,))
        require(t and (t["uid"]==uid or u["role"]=="support"),"Обращение не найдено.",404)
        t=ticket_view(t)
        if method=="GET":
            return t
        if method=="POST":
            action=data.get("action")
            if action=="support":
                role(u,"employee")
                t["rating"]="no"
                return save_ticket(db,t,*escalate())
            if action=="helpful":
                role(u,"employee")
                require(t["state"] in ("answered","reviewed"))
                t["rating"]="yes"
                db.run("UPDATE tickets SET rating=? WHERE id=?",("yes",obj))
                return t
            if action=="approve":
                role(u,"support")
                require(t["state"] in ("answered","pending"),"Обращение уже обработано.",409)
                p=getpart(db,field(data,"part"))
                answer=field(data,"answer",20000)
                # Reviewer controls the canonical reusable question, including clarified context.
                fq=field(data,"question",2000)
                if normalized(answer)==normalized(p["quote"]):
                    answer=plain_answer(fq,p["quote"])
                    require(answer,"Сформулируйте короткий ответ своими словами. Цитата будет приложена автоматически.")
                related=data.get("related",[])
                require(isinstance(related,list) and len(related)<=12 and all(isinstance(x,str) for x in related))
                aliases=question_aliases(data)
                if related:
                    eligible={c["id"] for c in pending_candidates(db,obj)}
                    require(set(related)<=eligible,"Состав группы изменился. Обновите обращение.",409)
                    for tid in sorted(set(related)):
                        other=db.one("SELECT * FROM tickets WHERE id=?" + (" FOR UPDATE" if db.pg else ""),(tid,))
                        require(other and other["state"]=="pending","Обращение уже обработано.",409)
                        aliases.append(other["question"])
                        save_ticket(db,ticket_view(other),"reviewed",message("support",answer,source(p),"Подтверждено службой качества"),[])
                store_faq(db,fq,answer,p,aliases=aliases)
                return save_ticket(db,t,"reviewed",message("support",answer,source(p),"Подтверждено службой качества"),[])
    if route=="parts" and method=="GET":
        return getpart(db,obj)
    if path=="catalog" and method=="GET":
        role(u,"support","employee")
        return catalog(db,query,False)
    if route=="documents":
        role(u,"support")
        if not obj and method=="GET":
            if query:
                return catalog(db,query,True)
            return db.rows("SELECT id,name,meta,tags,summary,status FROM docs ORDER BY name")
        if not obj and method=="POST":
            name=Path(field(data,"name",240)).name
            raw=base64.b64decode(field(data,"file",12_000_000),validate=True)
            doc=key()
            index(db,doc,name,raw,metadata(data))
            db.log(uid,"create document",doc)
            return dict(id=doc)
        doc=db.one("SELECT * FROM docs WHERE id=?",(obj,))
        require(doc,"Документ не найден.",404)
        if method=="GET":
            return dict(id=obj,name=doc["name"],parts=db.rows(
                "SELECT id,ref,heading,quote,tags FROM parts WHERE doc=? ORDER BY ordinal",(obj,)))
        if method=="PATCH":
            invalidate(db)
            db.run("UPDATE docs SET tags=?, summary=?,meta=? WHERE id=?",
                   (str(data.get("tags",doc["tags"])),str(data.get("summary",doc["summary"])),
                    json.dumps(metadata(data)) if "meta" in data else doc["meta"],obj))
            if "part" in data:
                require(db.run("UPDATE parts SET tags=? WHERE id=? AND doc=?",
                               (str(data.get("part_tags","")),data["part"],obj)).rowcount)
            return {}
        if method=="DELETE":
            invalidate(db)
            db.run("DELETE FROM docs WHERE id=?",(obj,))
            return {}
        if method=="PUT":
            raw=base64.b64decode(field(data,"file",12_000_000),validate=True)
            db.run("DELETE FROM docs WHERE id=?",(obj,))
            index(db,obj,field(data,"name",240),raw,json.loads(doc["meta"]))
            return {}
    if route=="faq":
        role(u,"support")
        if method=="GET" and not obj:
            groups=aliases_by_faq(db)
            rows=db.rows("SELECT f.*,d.name,p.ref FROM faq f JOIN docs d ON f.doc=d.id JOIN parts p ON f.part=p.id ORDER BY question")
            return [dict(r,aliases=groups[r["id"]]) for r in rows]
        if method=="POST" and not obj or method=="PATCH" and obj:
            p=getpart(db,field(data,"part"))
            aliases=question_aliases(data) if "aliases" in data or not obj else aliases_by_faq(db)[obj]
            if obj:
                require(db.run("DELETE FROM faq WHERE id=?",(obj,)).rowcount,"Запись не найдена.",404)
            fid=store_faq(db,field(data,"question",2000),field(data,"answer",20000),p,obj or None,
                      data.get("quality","Подтверждено службой качества"),aliases)
            db.log(uid,"save faq",fid)
            return {}
        if method=="DELETE" and obj:
            db.run("DELETE FROM faq WHERE id=?",(obj,))
            invalidate(db)
            return {}
    raise Error(404,"Маршрут не найден.")


def getpart(db,i):
    p=db.one("SELECT p.id,p.doc,p.ref,p.quote,p.heading,d.name FROM parts p JOIN docs d ON p.doc=d.id WHERE p.id=?",(i,))
    require(p,"Версия источника недоступна.",404)
    return p


def metadata(data):
    m=data.get("meta",{})
    require(isinstance(m,dict))
    return {k:str(m.get(k,""))[:500] for k in ("type","topic","kind","ocr")}


def pending_candidates(db, current):
    rows=db.rows("SELECT id,question,messages FROM tickets WHERE state='pending' AND id<>? ORDER BY updated DESC",(current,))
    candidates=[]
    for row in rows:
        turns=[m for m in json.loads(row["messages"]) if m["role"]=="user"]
        if len(turns)==1 and not turns[0].get("scope"):
            candidates.append({"id":row["id"],"question":row["question"]})
    return candidates


def question_aliases(data):
    aliases=data.get("aliases",[])
    require(isinstance(aliases,list) and len(aliases)<=60 and
            all(isinstance(x,str) and 0<len(x.strip())<=2000 and normalized(x) for x in aliases),
            "Укажите до 60 дополнительных формулировок длиной до 2000 символов.")
    return list(aliases)


def catalog(db,query,details):
    offset=int(query.get("offset","0"))
    require(0<=offset<=2**31-1)
    term=query.get("q","").strip().casefold().replace("ё","е")
    require(len(term)<=240)
    fold="lower" if db.pg else "casefold"
    column="name || ' ' || tags" if details else "name"
    pattern=term.replace("!","!!").replace("%","!%").replace("_","!_")
    fields="id,name,meta,tags,summary,status" if details else "id,name"
    sql=f"SELECT {fields} FROM docs WHERE replace({fold}({column}),'ё','е') LIKE ? ESCAPE '!'"
    if not details:
        sql+=" AND status='indexed'"
    rows=db.rows(sql+" ORDER BY name,id LIMIT 9 OFFSET ?",("%"+pattern+"%",offset))
    return {"items":rows[:8],"more":len(rows)>8}


def store_faq(db,q,a,p,fid=None,quality="Подтверждено службой качества",aliases=()):
    fid=fid or key()
    db.run("INSERT INTO faq VALUES (?,?,?,?,?,?)",(fid,normalized(q),a,p["doc"],p["id"],str(quality)[:100]))
    for phrase in dict.fromkeys(normalized(x) for x in (q,*aliases)):
        require(phrase,"Введите вопрос.")
        db.run("INSERT INTO faq_phrases VALUES (?,?)",(phrase,fid))
    invalidate(db)
    return fid


def search_request(method, path, data, token, synchronous):
    if synchronous:
        if path.startswith("tickets/"):
            data = {"ticket": path.split("/",1)[1], "choice": data.get("choice"), "text": data.get("text")}
        else:
            data = {"question": data.get("question"), "doc": data.get("doc")}
        path = "searches"
    obj = path.partition("/")[2]
    with transaction(method!="GET", repeatable=False) as db:
        if method != "GET":
            jobs.lock_queue(db)
        user = authenticate(db,token)
        role(user,"employee")
        state = jobs.access(db,user["id"],method,obj,data,synchronous)
    if state["state"] in ("queued","running") or method=="DELETE":
        jobs.start()
    if synchronous:
        while state["state"] in ("queued","running"):
            time.sleep(.05)
            with transaction() as db:
                state = jobs.access(db,user["id"],"GET",state["id"],{})
            if state["state"]=="queued":
                jobs.start()
        if state["state"] != "done":
            raise Error(state.get("code",409),state.get("error","Поиск отменён."))
        return state["ticket"]
    return state


def app(env,start):
    status=200
    kind="application/json; charset=utf-8"
    try:
        path=env["PATH_INFO"]
        method=env["REQUEST_METHOD"]
        if not path.startswith("/api/"):
            name={"/":"index.html","/app.js":"app.js","/style.css":"style.css","/openapi.yml":"openapi.yml"}.get(path)
            require(name and method=="GET","Не найдено.",404)
            folder=ROOT if name=="openapi.yml" else ROOT/"web"
            body=(folder/name).read_bytes()
            kind={"html":"text/html","css":"text/css","js":"text/javascript","yml":"application/yaml"}[name.split(".")[-1]]+"; charset=utf-8"
        else:
            length=int(env.get("CONTENT_LENGTH") or 0)
            require(0<=length<=12_100_000,"Слишком большой запрос.",413)
            data=json.loads(env["wsgi.input"].read(length)) if length else {}
            require(isinstance(data,dict))
            route=path[5:]
            token=env.get("HTTP_AUTHORIZATION","").removeprefix("Bearer ")
            sync=method=="POST" and (route=="tickets" or route.startswith("tickets/") and data.get("action")=="reply")
            if route.partition("/")[0]=="searches" or sync:
                result=search_request(method,route,data,token,sync)
                if not sync and method=="POST":
                    status=202
            else:
                query={k:v[0] for k,v in parse_qs(env.get("QUERY_STRING",""),keep_blank_values=True).items()}
                with transaction(method!="GET") as db:
                    result=dispatch(db,method,route,data,token,query)
            body=json.dumps(result,ensure_ascii=False).encode()
    except Exception as e:
        status,msg=error_details(e)
        body=json.dumps({"error":msg},ensure_ascii=False).encode()
    start(f"{status} {HTTPStatus(status).phrase}",[("Content-Type",kind),("Content-Length",str(len(body))),("Cache-Control","no-store"),("X-Content-Type-Options","nosniff")])
    return [body]
