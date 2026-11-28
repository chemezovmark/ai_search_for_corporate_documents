import base64
import io
import json
import os
from pathlib import Path
import tempfile
import time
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
        # A synchronous client can receive the committed result just before the
        # queue supervisor exits. Finish its cleanup before removing this DB.
        from controller import jobs
        def finish_worker():
            worker=jobs._runner
            if worker:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.addCleanup(finish_worker)
        init(True)
        self.tokens={login:self.call("login","POST",dict(login=login,password="Demo-"+login+"-2026"))["token"]
                     for login in ("employee","quality","admin")}

    def call(self,path,method="GET",data=None,as_user=None,status=200):
        body=json.dumps(data or {}).encode()
        path,_,query=path.partition("?")
        env={"REQUEST_METHOD":method,"PATH_INFO":"/api/"+path,"QUERY_STRING":query,"wsgi.input":io.BytesIO(body),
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

    def test_document_handoff_with_shorthand_and_stage_confirmation(self):
        root = Path(__file__).resolve().parent.parent
        with patch.dict(os.environ, {"SEED_DIR": str(root)}):
            init(True)
        for query, use_button in [
            ("Какой сотрудник отвечает за передачу доков на след этап?", True),
            ("Какой сотрудник отвечает за передачу документов на следующий этап?", False),
        ]:
            with self.subTest(query=query):
                ticket = self.ask(query)
                self.assertEqual(ticket["question"], query)
                self.assertEqual(ticket["state"], "clarify")
                preview = ticket["messages"][-1]
                self.assertIn("SS (менеджер по продаже решений)", preview["text"])
                self.assertIn("инициацию проекта", preview["text"])
                choice = next(c for c in ticket["choices"] if "Запрос на инициацию" in c["label"])
                data = {"choice": choice["id"]} if use_button else {"text": "с пресейла на инициацию проекта"}
                result = self.call("tickets/" + ticket["id"], "POST", {"action": "reply", **data}, "employee")
                self.assertEqual(result["state"], "answered")
                answer = result["messages"][-1]
                self.assertIn("Запросить РП", answer["text"])
                self.assertIn("до начала процесса согласования", answer["text"])
                self.assertEqual([s["ref"] for s in answer["sources"]], ["п. 1.2", "п. 1.3", "п. 1.4"])
                for s in answer["sources"]:
                    self.assertEqual(s["name"], "Проектная деятельность Дирекции ИБ.docx")
                    self.assertIn(s["excerpt"], s["quote"])
        reverse = self.ask("Кто передаёт документы с инициации на пресейл?")
        self.assertNotIn("менеджер по продаже решений", reverse["messages"][-1]["text"].lower())

    def test_handoff_choices_keep_competing_roles_and_documents_separate(self):
        for name, role in [("Розница", "Оператор"), ("Опт", "Координатор")]:
            self.upload(name + ".txt", "1. Регистрация\n1.1. " + role + " передаёт документы на следующий этап.")
        ticket = self.ask("Кто передаёт доки на след. этап?")
        self.assertEqual(ticket["state"], "clarify")
        self.assertEqual(len(ticket["choices"]), 2)
        choice = next(c for c in ticket["choices"] if "Опт" in c["label"])
        result = self.call("tickets/" + ticket["id"], "POST", {"action":"reply","choice":choice["id"]}, "employee")
        self.assertEqual(result["state"], "answered")
        answer = result["messages"][-1]
        self.assertIn("Координатор", answer["text"])
        self.assertEqual([s["name"] for s in answer["sources"]], ["Опт.txt"])

    def test_abbreviations_from_new_documents_and_scope(self):
        logistics = self.upload("Отгрузка.txt", "Экспедитор подписывает транспортную накладную.")
        for question in ["Кто подписывает трансп накладную?", "Кто подписывает трансп.накл.?"]:
            with self.subTest(question=question):
                ticket = self.ask(question)
                self.assertEqual(ticket["question"], question)
                self.assertEqual(ticket["state"], "answered")
                self.assertEqual(ticket["messages"][-1]["text"], "Экспедитор.")
                self.assertEqual(ticket["messages"][-1]["source"]["doc"], logistics)

        calendar = self.upload("Редакция.txt", "Редактор готовит календарь.")
        estimate = self.upload("Смета.txt", "Инженер готовит калькуляцию.")
        question = "Привет, кто готовит кал.?"
        ticket = self.ask(question)
        self.assertEqual(ticket["state"], "clarify")
        self.assertEqual({c["label"] for c in ticket["choices"]}, {"календарь", "калькуляцию"})
        reply = self.call("tickets/" + ticket["id"], "POST", {"action":"reply","text":"калькуляцию"}, "employee")
        self.assertEqual(reply["messages"][-1]["text"], "Инженер.")
        self.assertEqual(reply["messages"][-1]["source"]["doc"], estimate)
        scoped = self.call("tickets", "POST", {"doc":calendar,"question":question}, "employee")
        self.assertEqual(scoped["messages"][-1]["text"], "Редактор.")
        self.call("documents/" + calendar, "DELETE", as_user="quality")
        self.assertEqual(self.ask(question)["messages"][-1]["text"], "Инженер.")

    def test_abbreviation_keeps_complete_words_conditions_and_numbers(self):
        from controller.query import corpus_shorthand
        rows = [dict(heading="", quote="Подписывает актив. Акт готов. Транспортную накладную оформляют без оплаты.")]
        self.assertEqual(corpus_shorthand("Кто подписывает акт.", rows), ("Кто подписывает акт.", None))
        question = "Кто не оформляет трансп. накладную без оплаты до 15 мая?"
        self.assertEqual(corpus_shorthand(question, rows), (question.replace("трансп.", "транспортную"), None))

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

    def test_shared_docx_table_and_upgrade_without_reupload(self):
        from zipfile import ZipFile
        topic = "Технологии искусственного интеллекта в отраслях экономики"
        raw = io.BytesIO()
        with ZipFile(raw, "w") as z:
            z.writestr("word/document.xml", f'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                <w:body><w:p><w:r><w:t>Паспорт команды</w:t></w:r></w:p><w:tbl><w:tr>
                <w:tc><w:p><w:r><w:t>10</w:t></w:r></w:p></w:tc>
                <w:tc><w:p><w:r><w:t>Направление</w:t></w:r></w:p></w:tc>
                <w:tc><w:p><w:r><w:t>{topic}</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>''')
        doc = self.call("documents","POST",dict(name="Паспорт команды.docx",
                        file=base64.b64encode(raw.getvalue()).decode()),"quality")["id"]
        sources = self.call("documents/"+doc,as_user="quality")["parts"]
        self.assertEqual(self.ask(topic)["messages"][-1]["source"]["id"], sources[1]["id"])
        with transaction(True) as db:
            db.run("UPDATE parts SET tags='правка' WHERE id=?", (sources[0]["id"],))
            db.run("DELETE FROM parts WHERE id=?", (sources[1]["id"],))
            db.run("DELETE FROM schema_steps WHERE name='table_cells_v1'")
        init(True)
        init(True)
        new = self.call("documents/"+doc,as_user="quality")["parts"]
        self.assertEqual((len(new), new[0]["id"], new[0]["tags"]), (2, sources[0]["id"], "правка"))
        result = self.ask(topic)
        self.assertEqual(result["state"], "answered")
        self.assertIn(topic,result["messages"][-1]["source"]["quote"])

    def test_search_fifo_cancellation_and_visibility(self):
        from controller import jobs
        self.call("users","POST",dict(login="other",password="Demo-other-2026",role="employee"),"admin")
        self.tokens["other"]=self.call("login","POST",dict(login="other",password="Demo-other-2026"))["token"]
        def submit(q,owner="employee",**extra):
            return self.call("searches","POST",dict(question=q,**extra),owner,202)
        with patch("controller.jobs.start"):
            first=submit("Как оформить договор?")
            active=jobs.claim()
            self.assertEqual(active["id"], first["id"])
            second=submit("Кто подписывает договор?", "other",request_id="1"*32)
            third=submit("Когда подписать договор?")
            self.assertEqual((second["position"],third["position"]), (1,2))
            self.assertEqual(submit("Кто подписывает договор?", "other",request_id="1"*32),second)
            self.call("searches/"+second["id"],as_user="employee",status=404)
            self.call("searches/"+second["id"],"DELETE",as_user="employee",status=404)
            self.call("searches/"+second["id"],"DELETE",as_user="other")
            self.assertEqual(self.call("searches/"+third["id"],as_user="employee")["position"],1)
            # Cancellation even after the answer is calculated must win before publication.
            from controller.service import draft_question
            def cancel_during_compute(*args):
                result=draft_question(*args)
                self.call("searches/"+first["id"],"DELETE",as_user="employee")
                return result
            with patch("controller.jobs.draft_question",side_effect=cancel_during_compute):
                jobs.perform(active["id"],active["attempt"])
            self.assertEqual(self.call("tickets",as_user="employee"),[])
            last=jobs.claim()
            self.assertEqual(last["id"],third["id"])
            jobs.perform(last["id"],last["attempt"])
            done=self.call("searches/"+last["id"],"DELETE",as_user="employee")
            self.assertEqual(done["state"],"done")
            self.assertEqual(len(self.call("tickets",as_user="employee")),1)
            self.assertEqual(self.call("tickets",as_user="other"),[])

    def test_expired_worker_cannot_publish_twice(self):
        from controller import jobs
        with patch("controller.jobs.start"):
            first=self.call("searches","POST",dict(question="Кто подписывает договор?"),"employee",202)
            expired=jobs.claim()
            with transaction(True) as db:
                db.run("UPDATE searches SET touched=0 WHERE id=?", (first["id"],))
            owner=jobs.claim()
            self.assertNotEqual(expired["attempt"],owner["attempt"])
            jobs.perform(first["id"],expired["attempt"])
            self.assertEqual(self.call("tickets",as_user="employee"),[])
            jobs.perform(first["id"],owner["attempt"])
            self.assertEqual(len(self.call("tickets",as_user="employee")),1)

    def test_async_search_result_and_cancelled_followup(self):
        q="Кто подписывает акт?"
        self.upload("Подписание.txt","Директор подписывает акт.")
        job=self.call("searches","POST",dict(question=q),"employee",202)
        deadline=time.monotonic()+10
        while job["state"] in ("queued","running") and time.monotonic()<deadline:
            time.sleep(.05)
            job=self.call("searches/"+job["id"],as_user="employee")
        self.assertEqual(job["state"],"done",job)
        t=job["ticket"]
        self.assertEqual(t["messages"][-1]["text"],"Директор.")
        with patch("controller.jobs.start"):
            follow=self.call("searches","POST",dict(ticket=t["id"],text="Когда подписывают акт?"),"employee",202)
            self.call("searches/"+follow["id"],"DELETE",as_user="employee")
        self.assertEqual(self.call("tickets/"+t["id"],as_user="employee"),t)

    def test_review_group_and_alias_lifecycle(self):
        q1="Кто подписывает заявку на транспорт?"
        q2="Кто подписывает транспортную заявку?"
        first, second = self.ask(q1), self.ask(q2)
        doc=self.upload("Транспорт.txt","Диспетчер проверяет заявки на транспорт.")
        part=self.call("documents/"+doc,as_user="quality")["parts"][0]["id"]
        similar=self.call("tickets/"+first["id"]+"/similar",as_user="quality")
        self.assertIn(second["id"],[t["id"] for t in similar])
        alias="К кому обратиться за подписью?"
        self.call("tickets/"+first["id"],"POST",dict(action="approve",question=q1,answer="К диспетчеру.",
                  part=part,aliases=[alias],related=[second["id"]]),"quality")
        self.assertEqual(self.call("tickets/"+second["id"],as_user="employee")["state"],"reviewed")
        entry,=self.call("faq",as_user="quality")
        self.assertEqual(len(entry["aliases"]),2)
        for q in (alias,q1,q2):
            self.assertEqual(self.ask(q)["messages"][-1]["text"],"К диспетчеру.")
        self.call("faq","POST",dict(question=alias,answer="Другой ответ.",part=part),"quality",409)
        self.call("faq/"+entry["id"],"PATCH",dict(question=q1,answer="Обратитесь к диспетчеру.",part=part),"quality")
        self.assertEqual(self.ask(alias)["messages"][-1]["text"],"Обратитесь к диспетчеру.")
        self.call("documents/"+doc,"DELETE",as_user="quality")
        self.assertNotEqual(self.ask(alias)["state"],"reviewed")

    def test_document_suggestions_and_scope(self):
        for i in range(10):
            self.upload(f"Раздел {i}.txt","Диспетчер подписывает акт.")
        self.assertEqual(len(self.call("catalog",as_user="employee")["items"]),8)
        self.assertTrue(self.call("documents?q=РАЗДЕЛ",as_user="quality")["more"])
        self.assertEqual(len(self.call("documents?offset=8",as_user="quality")["items"]),2)
        self.assertFalse(self.call("catalog?q=%25",as_user="employee")["items"])
        suggestion,=self.call("catalog?q=РАЗДЕЛ+9",as_user="employee")["items"]
        self.assertEqual(set(suggestion),{"id","name"})
        t=self.call("tickets","POST",dict(question="Кто подписывает акт?",doc=suggestion["id"]),"employee")
        self.assertEqual(t["messages"][-1]["source"]["doc"],suggestion["id"])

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
