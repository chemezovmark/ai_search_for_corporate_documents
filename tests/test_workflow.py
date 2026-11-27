import base64
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from controller.api import app
from manage import init
from knowledge.store import transaction


class Workflow(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config=patch.dict(os.environ,dict(SQLITE_PATH=temp.name+"/db",SEED_DIR=temp.name,
                                               DATABASE_URL="",NEURAL_URL="",OLLAMA_URL="",TAG_MODEL=""))
        self.config.start()
        self.addCleanup(self.config.stop)
        init(True)
        self.tokens={login:self.call("login","POST",dict(login=login,password="Demo-"+login+"-2026"))["token"]
                     for login in ("employee","quality","admin")}

    def call(self,path,method="GET",data=None,as_user=None,status=200):
        body=json.dumps(data or {}).encode()
        env={"REQUEST_METHOD":method,"PATH_INFO":"/api/"+path,"wsgi.input":io.BytesIO(body),
             "CONTENT_LENGTH":str(len(body)), "HTTP_AUTHORIZATION":"Bearer "+(
                 self.tokens[as_user] if as_user else "")}
        res=[]
        doc=json.loads(b"".join(app(env,lambda code,headers:res.append(code))))
        self.assertEqual(int(res[0][:3]),status,doc)
        return doc

    def upload(self,name,content):
        return self.call("documents","POST",dict(name=name,file=base64.b64encode(content.encode()).decode()),"quality")["id"]

    def ask(self,q):
        return self.call("tickets","POST",dict(question=q),"employee")

    def test_document_choice_then_quote(self):
        for n,person in [('Север','Координатор'),('Юг','Менеджер')]:
            self.upload(n+'.txt',person+' назначает руководителя проекта.')
        t=self.ask('Кто назначает руководителя проекта?')
        self.assertEqual(t["state"],"clarify")
        chosen=t["choices"][0]
        t=self.call("tickets/"+t["id"],"POST",dict(action="reply",choice=chosen["id"]),"employee")
        self.assertEqual(t["state"],"answered")
        self.assertEqual(t["messages"][-1]["source"]["name"],chosen["label"])

    def test_quality_cycle_then_remove_source(self):
        q="Как оформить перенос лицензии?"
        t=self.ask(q)
        self.assertEqual(t["state"],"pending")
        doc=self.upload("Разъяснение.txt","Заявку на перенос направляют координатору.")
        part=self.call("documents/"+doc,as_user="quality")["parts"][0]
        self.call("tickets/"+t["id"],"POST",dict(action="approve",part=part["id"],question=q,answer=part["quote"]),"employee",403)
        t=self.call("tickets/"+t["id"],"POST",dict(action="approve",part=part["id"],question=q,answer=part["quote"]),"quality")
        self.assertEqual(t["state"],"reviewed")
        answer=self.ask("Подскажите, как оформить перенос лицензии?")["messages"][-1]
        self.assertEqual(answer["level"],"Подтверждено службой качества")
        self.assertEqual(answer["source"]["quote"],part["quote"])
        self.call("documents/"+doc,"PUT",dict(file="!!!",name="Новое.txt"),"quality",400)
        self.assertEqual(len(self.call("faq",as_user="quality")),1)
        self.call("documents/"+doc,"DELETE",as_user="quality")
        self.assertEqual(self.ask(q)["state"],"pending")
        self.assertEqual(self.call("tickets/"+t["id"],as_user="employee")["messages"][-1]["source"]["quote"],part["quote"])

    def test_accounts_and_isolation(self):
        self.call("users",as_user="quality",status=403)
        self.call("stats",status=401)
        self.call("users","POST",dict(login="reader",password="Good-password",role="employee"),"admin")
        self.tokens["reader"]=self.call("login","POST",dict(login="reader",password="Good-password"))["token"]
        t=self.ask("Кто ответственный?")
        self.call("tickets/"+t["id"],as_user="reader",status=404)
        uid=next(u["id"] for u in self.call("users",as_user="admin") if u["login"]=="reader")
        self.call("users/"+uid,"PATCH",dict(active=False,role="employee"),"admin")
        self.call("me",as_user="reader",status=401)

    def test_reindex_replaces_search_and_invalidates_review(self):
        doc=self.upload("Тест.txt","Координатор подписывает акт приёмки.")
        q="Кто подписывает акт приёмки?"
        t=self.ask(q)
        self.assertEqual(t["state"],"answered")
        p=t["messages"][-1]["source"]
        self.call("tickets/"+t["id"],"POST",dict(action="approve",question=q,answer=p["quote"],part=p["id"]),"quality")
        self.assertEqual(self.ask(q)["state"],"reviewed")
        raw="Директор подписывает акт приёмки."
        self.call("documents/"+doc,"PUT",dict(name="Новая версия.txt",file=base64.b64encode(raw.encode()).decode()),"quality")
        result=self.ask(q)["messages"][-1]
        self.assertEqual(result["text"],"Директор.")
        self.assertEqual(result["source"]["quote"],raw)
        self.call("parts/"+p["id"],as_user="employee",status=404)

    def test_internal_api_and_ocr_queue(self):
        from neural.api import app as internal
        raw=json.dumps([[{"ref":"1","heading":"Порядок","quote":"Сотрудник направляет заявку."}]]).encode()
        env={"REQUEST_METHOD":"POST","PATH_INFO":"/annotate","wsgi.input":io.BytesIO(raw),"CONTENT_LENGTH":str(len(raw))}
        result=json.loads(b"".join(internal(env,lambda *args:None)))
        self.assertIn("заявку",result["parts"][0]["tags"])
        import struct,zlib
        def chunk(name,data):
            return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data))
        png=(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,0,0,0,0))
             +chunk(b"IDAT",zlib.compress(b"\x00\xff"))+chunk(b"IEND",b""))
        doc=self.call("documents","POST",dict(name="Скан.png",file=base64.b64encode(png).decode()),"quality")["id"]
        self.assertEqual(self.call("documents",as_user="quality")[0]["status"],"needs_ocr")
        self.assertEqual(self.call("documents/"+doc,as_user="quality")["parts"],[])

    def test_smalltalk_and_unrelated_messages_do_not_open_tickets(self):
        with patch("controller.service.infer",side_effect=AssertionError("unneeded ranking")):
            for q in ["привет как дела", "Добрый вечер!", "Расскажи анекдот"]:
                result=self.ask(q)
                self.assertEqual(result["state"],"off_topic")
                self.assertIsNone(result["id"])
        self.assertEqual(self.ask("Назови столицу Франции")["state"],"off_topic")
        self.assertEqual(self.call("tickets",as_user="employee"),[])
        self.assertEqual(self.call("stats",as_user="admin")["requests_hour"],0)
        self.upload("Подписание.txt","Директор подписывает акт приёмки.")
        self.assertEqual(self.ask("Привет, кто подписывает акт приёмки?")["messages"][-1]["text"],"Директор.")

    def test_ignore_list_lifecycle(self):
        self.upload("Подписание.txt","Директор подписывает акт приёмки.")
        q="Кто подписывает акт приёмки, абракадабра?"
        self.assertNotEqual(self.ask(q)["state"],"answered")
        for login in ("employee","quality"):
            self.call("ignore-words","POST",{"word":"подписывает"},login,403)
        self.call("ignore-words","POST",{"word":"не"},"admin",400)
        self.call("ignore-words","POST",{"word":"АбРаКаДаБрА"},"admin")
        result=self.ask(q)
        self.assertEqual(result["question"],q)
        self.assertEqual(result["messages"][-1]["text"],"Директор.")
        self.call("ignore-words","DELETE",{"word":"абракадабра"},"admin")
        self.call("ignore-words","DELETE",{"word":"скажите"},"admin")
        init(True)
        self.assertNotIn("скажите",self.call("ignore-words",as_user="admin")["words"])
        self.assertNotEqual(self.ask(q)["state"],"answered")

    def test_dynamic_deadlines_and_followup(self):
        root=Path(__file__).resolve().parent.parent
        with patch.dict(os.environ,{"SEED_DIR":str(root)}):
            init(True)
        ticket=self.ask("Какие рекомендуемые сроки выдачи оценок?")
        self.assertEqual(ticket["state"],"clarify")
        self.assertEqual(len(ticket["choices"]),2)
        reply=lambda data:self.call("tickets/"+ticket["id"],"POST",{"action":"reply",**data},"employee")
        chatter=reply({"text":"спасибо!"})
        self.assertEqual(chatter["choices"],ticket["choices"])
        self.assertEqual(chatter["messages"],ticket["messages"])
        first=reply({"text":"для бюджетных"})
        self.assertIn("3 рабочих дня",first["messages"][-1]["text"])
        second=reply({"text":"А для точных?"})
        self.assertIn("5 рабочих дней",second["messages"][-1]["text"])
        self.assertNotIn("3 рабочих",second["messages"][-1]["text"])
        self.assertIn("3 рабочих",second["messages"][-1]["source"]["quote"])
        self.assertIn(self.ask("Можно ли оформить запрос РП после согласования договора?")["state"],("clarify","pending"))

    def test_two_conditions_in_one_document(self):
        self.upload("Подписание.txt","Директор подписывает акт до оплаты.\nБухгалтер подписывает акт после оплаты.")
        t=self.ask("Кто подписывает акт?")
        self.assertEqual(len(t["choices"]),2)
        reply=self.call("tickets/"+t["id"],"POST",dict(action="reply",text="после оплаты"),"employee")
        self.assertEqual(reply["state"],"answered")
        self.assertIn("Бухгалтер",reply["messages"][-1]["source"]["quote"])
        self.assertIn("бухгалтер",reply["messages"][-1]["text"].lower())
        self.assertIn("после оплаты",self.ask("Кто подписывает акт после оплаты?")["messages"][-1]["text"].lower())

    def test_profiles_for_all_roles(self):
        for name,role in [("admin","admin"),("quality","support"),("employee","employee")]:
            profile=self.call("me",as_user=name)
            self.assertEqual((profile["login"],profile["role"]),(name,role))
        self.call("documents",as_user="quality")
        self.call("users",as_user="admin")
        self.call("documents",as_user="employee",status=403)

    def test_optional_paraphrase_checks_its_evidence(self):
        from neural.answer import write_answer
        quote="Обмен допускается в пределах 10 дней."
        with patch.dict(os.environ,dict(OLLAMA_URL="http://unused",ANSWER_MODEL="test")):
            draft={"answer":"На обмен есть 10 дней.","evidence":quote}
            with patch("neural.answer.generate",side_effect=[draft,{"grounded":True}]):
                self.assertEqual(write_answer("Какой срок обмена?",quote),draft["answer"])
            with patch("neural.answer.generate",side_effect=[draft,{"grounded":False}]):
                self.assertIsNone(write_answer("Какой срок обмена?",quote))
            with patch("neural.answer.generate",return_value={**draft,"answer":"На обмен есть 20 дней."}):
                self.assertIsNone(write_answer("Какой срок обмена?",quote))
            with patch("neural.answer.generate",side_effect=OSError):
                self.assertIsNone(write_answer("Какой срок обмена?",quote))

    def test_research_answer_through_employee_api_and_history(self):
        self.upload("Реестр.txt","Оператор заполняет талон на перевозку.")
        self.upload("Перевозка.txt","Диспетчер забирает заполненный талон.")

        def ollama(req,timeout):
            payload=json.loads(req.data)
            facts=json.loads(payload["prompt"])
            if "documents" not in facts:
                obj={"queries":["талон на перевозку","заполненный талон диспетчер"]}
            elif "candidate" in facts or "claims" in facts:
                obj={"grounded":True}
            else:
                docs={p["document"]:p for p in facts["documents"]}
                obj={"action":"answer","claims":[
                    {"key":docs[name]["key"],"text":answer,"quote":docs[name]["passage"]}
                    for name,answer in [("Реестр.txt","Сначала талон заполняет оператор."),
                                        ("Перевозка.txt","Затем за ним приходит диспетчер.")]]}
            return io.BytesIO(json.dumps({"response":json.dumps(obj)}).encode())

        with patch.dict(os.environ,dict(OLLAMA_URL="http://local-test",ANSWER_MODEL="fixture",EMBED_MODEL="")),patch("neural.answer.urlopen",side_effect=ollama):
            t=self.ask("Как этот документ попадает к следующему участнику?")
        self.assertEqual(t["state"],"answered")
        saved=self.call("tickets/"+t["id"],as_user="employee")
        self.assertEqual(len(saved["messages"][-1]["sources"]),2)
        self.assertIn("диспетчер",saved["messages"][-1]["text"])

    def test_service_help_is_separate_from_quality_queue(self):
        t=self.ask("Может ли агент самостоятельно добавить ответ в базу знаний?")
        self.assertEqual(t["state"],"info")
        self.assertIsNone(t["id"])
        self.assertIn("службы качества",t["messages"][-1]["text"])
        self.assertEqual(self.call("tickets",as_user="quality"),[])

    def test_supplied_regulations(self):
        root=Path(__file__).resolve().parent.parent
        with patch.dict(os.environ,{"SEED_DIR":str(root)}):
            init(True)
        t=self.ask("Когда запрос РП должен оформляться?")
        self.assertEqual(t["state"],"answered")
        self.assertEqual(t["messages"][-1]["text"],"Запросите РП до того, как начнут согласовывать договор с заказчиком.")
        self.assertIn("до начала процесса согласования договора",t["messages"][-1]["source"]["quote"])
        self.assertEqual(t["messages"][-1]["source"]["ref"],"п. 1.4")
        self.assertEqual(self.ask("Кто создает заявку на расчёт в CRM?")["state"],"clarify")
        self.assertEqual(self.ask("Можно ли перенести лицензию на другое юрлицо?")["state"],"pending")


if __name__=="__main__":
    unittest.main()
