import base64
import binascii
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import time
import zipfile
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs
from xml.etree.ElementTree import ParseError

from controller.auth import password, verify
from controller.query import PROTECTED, ignore_words
from controller.language import conversation_text, deadline_matches, deadline_options, PERSONAL, has_work_context, plain_answer
from neural.search import stems
from neural.api import infer
from controller.service import ask, decide, escalate, message, normalized, resolve_choice, save_ticket, source, ticket_view
from knowledge.store import digest, index, invalidate, key, transaction

ROOT = Path(__file__).resolve().parent.parent
logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(message)s")


class Error(Exception):
    def __init__(self, code, msg):
        self.code, self.msg = code, msg


def require(value, msg="Некорректные данные.", code=400):
    if not value:
        raise Error(code,msg)


def field(data,k,limit=4000):
    s=data.get(k)
    require(isinstance(s,str) and 0 < len(s.strip()) <= limit, "Проверьте поле «"+k+"».")
    return s.strip()


def role(user,*allowed):
    require(user["role"] in allowed,"Недостаточно прав.",403)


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
    u=db.one("""SELECT u.id,u.role,u.login FROM tokens t JOIN users u ON u.id=t.uid
                WHERE t.id=? AND expires>? AND active=1""",(digest(token),int(time.time())))
    require(u,"Войдите в систему.",401)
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
        if not obj and method=="POST":
            role(u,"employee")
            t=ask(db,uid,field(data,"question",1500))
            if t["id"]:
                db.log(uid,"create ticket",t["id"])
            return t
        role(u,"employee","support")
        if not obj and method=="GET":
            sql="SELECT id,question,state,rating,updated FROM tickets"
            return db.rows(sql+(" WHERE uid=?" if u["role"]=="employee" else "")+" ORDER BY updated DESC",
                           (uid,) if u["role"]=="employee" else ())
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
            if action=="reply":
                role(u,"employee")
                require(t["state"] in ("clarify","pending","reviewed","answered"),"Обращение уже обработано.",409)
                choice=data.get("choice")
                opts={c["id"]:c["label"] for c in t["choices"]}
                require(not choice or choice in opts)
                q=opts[choice] if choice else field(data,"text",1000)
                clean,smalltalk=conversation_text(q)
                if not choice and (smalltalk or PERSONAL.search(clean) and not has_work_context(clean)):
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
                    return save_ticket(db,t,*escalate())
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
                return save_ticket(db,t,*outcome)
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
                store_faq(db,fq,answer,p)
                return save_ticket(db,t,"reviewed",message("support",answer,source(p),"Подтверждено службой качества"),[])
    if route=="parts" and method=="GET":
        return getpart(db,obj)
    if route=="documents":
        role(u,"support")
        if not obj and method=="GET":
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
            return db.rows("SELECT f.*,d.name,p.ref FROM faq f JOIN docs d ON f.doc=d.id JOIN parts p ON f.part=p.id ORDER BY question")
        if method=="POST" and not obj or method=="PATCH" and obj:
            p=getpart(db,field(data,"part"))
            if obj:
                require(db.run("DELETE FROM faq WHERE id=?",(obj,)).rowcount,"Запись не найдена.",404)
            fid=store_faq(db,field(data,"question",2000),field(data,"answer",20000),p,obj or None,
                      data.get("quality","Подтверждено службой качества"))
            db.log(uid,"save faq",fid)
            return {}
        if method=="DELETE" and obj:
            db.run("DELETE FROM faq WHERE id=?",(obj,))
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


def store_faq(db,q,a,p,fid=None,quality="Подтверждено службой качества"):
    fid=fid or key()
    db.run("INSERT INTO faq VALUES (?,?,?,?,?,?)",(fid,normalized(q),a,p["doc"],p["id"],str(quality)[:100]))
    return fid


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
            with transaction(method!="GET") as db:
                result=dispatch(db,method,path[5:],data,env.get("HTTP_AUTHORIZATION","").removeprefix("Bearer "),{})
            body=json.dumps(result,ensure_ascii=False).encode()
    except Exception as e:
        if isinstance(e,Error):
            status,msg=e.code,e.msg
        elif isinstance(e,(ValueError,KeyError,zipfile.BadZipFile,ParseError,binascii.Error)):
            status,msg=400,"Проверьте данные и формат файла."
        elif isinstance(e,sqlite3.IntegrityError) or getattr(e,"sqlstate","") in ("23505","23503"):
            status,msg=409,"Запись уже существует или источник изменился."
        else:
            logging.error("request_failed %s",type(e).__name__)
            status,msg=503,"Сервис временно недоступен. Повторите запрос."
        body=json.dumps({"error":msg},ensure_ascii=False).encode()
    start(f"{status} {HTTPStatus(status).phrase}",[("Content-Type",kind),("Content-Length",str(len(body))),("Cache-Control","no-store"),("X-Content-Type-Options","nosniff")])
    return [body]
