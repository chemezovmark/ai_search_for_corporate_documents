import json
import os
import unittest
from unittest.mock import patch

from neural.research import research
from neural.retrieval import PassageIndex
from controller.analysis import conflict_pair
from controller.routing import absent_subject


def row(key,name,ref,text,heading="Порядок работы",vector=None):
    return dict(id=key,doc=name,name=name+".txt",ref=ref,quote=text,heading=heading,tags="",vector=vector or [])


class Research(unittest.TestCase):
    def test_neighbor_without_search_terms_can_be_cited_by_its_own_id(self):
        anchor = dict(row("a","Правила","п. 1.1","Для пропуска оформляют карточку."), ordinal=1)
        neighbor = dict(row("b","Правила","п. 1.2","Затем координатор уведомляет охрану."), ordinal=2)
        other_section = dict(row("c","Правила","п. 2.1","Директор заказывает такси.",heading="Транспорт"), ordinal=3)
        other_doc = dict(row("d","Архив","п. 1.2","Бухгалтер сверяет записи."), ordinal=2)

        def model(instruction, data):
            if "queries" in instruction:
                return {"queries": []}
            if "claims" in data:
                return {"grounded": True}
            passages = {p["id"]: p for p in data["documents"]}
            self.assertEqual(set(passages), {"a", "b"})
            return {"action":"answer", "claims":[{"key": passages["b"]["key"],
                    "text":"Охрану уведомляет координатор.", "quote":neighbor["quote"]}]}

        with patch.dict(os.environ, dict(OLLAMA_URL="http://unused",ANSWER_MODEL="fixture",EMBED_MODEL="")), \
                patch("neural.research.generate", side_effect=model):
            result = research("Что делают после оформления пропуска?", "пропуска", [neighbor,other_section,anchor,other_doc])
        self.assertEqual(result["claims"][0]["id"], "b")

    def test_paraphrased_multistep_question_uses_several_real_passages(self):
        register=row("a","Комплектация","п. 1.2","Комплектовщик помещает накладную в синий лоток.")
        dispatch=row("b","Отгрузка","п. 4.3","Курьер забирает накладную из лотка.")
        distractors=[row(str(i),"Архив","п. 1.1","Договор хранится в архиве.") for i in range(18)]

        def model(system,data):
            if "queries" in system:
                return {"queries":["накладная лоток","курьер забирает"]}
            if "каждый тезис" in system:
                return {"grounded":True}
            docs={p["id"]:p for p in data["documents"]}
            self.assertIn("a",docs)
            self.assertIn("b",docs)
            return {"action":"answer","claims":[{"text":"Сначала накладную кладут в синий лоток.",
                    "key":docs["a"]["key"],"quote":register["quote"]},
                   {"text":"Затем её забирает курьер.","key":docs["b"]["key"],"quote":dispatch["quote"]}]}
        with patch.dict(os.environ,dict(OLLAMA_URL="http://unused",ANSWER_MODEL="fixture",EMBED_MODEL="")),patch("neural.research.generate",side_effect=model):
            result=research("Как эта бумага попадёт к доставщику?","бумага доставщик",distractors+[register,dispatch])
        self.assertEqual([c["id"] for c in result["claims"]],["a","b"])

    def test_invented_citation_and_rejected_verification_block_answer(self):
        p=row("abc","Правила","п. 2.1","Проверку проводит мастер.")
        with patch.dict(os.environ,dict(OLLAMA_URL="http://unused",ANSWER_MODEL="fixture",EMBED_MODEL="")):
            for span in ("Этого утверждения в документе нет.",p["quote"]):
                claim=dict(action="answer",claims=[dict(text="Проверяет директор.",key="1",quote=span)])
                with patch("neural.research.generate",side_effect=[dict(queries=[]),claim,dict(grounded=False)]):
                    self.assertEqual(research("Кто проводит проверку?","проверку",[p])["action"],"unverified")

    def test_semantic_candidate_without_shared_words(self):
        a=row("a","Первый","п. 1.1","Бумаги передают курьеру.",vector=[1,0])
        b=row("b","Второй","п. 2.1","Инвентаризацию назначает директор.",vector=[0,1])
        self.assertEqual(PassageIndex([b,a]).search("почта",[1,0])[0]["id"],"a")

    def test_suggests_longer_formulations_preserving_conditions(self):
        from controller.clusters import similar_questions
        q="Как оформить перенос лицензии терминала?"
        longer={"id":"1","question":"Куда направить заявку на перенос лицензии терминала?"}
        different={"id":"2","question":"Как оформить перенос лицензии терминала без оплаты?"}
        self.assertEqual(similar_questions(q,[different,longer]),[longer])

    def test_contract_subtype_depends_on_live_corpus(self):
        q="Кто подписывает агентский договор?"
        ordinary=row("a","Договор","п. 1.1","Директор подписывает договор с заказчиком.")
        agency=row("b","Представительство","п. 1.1","Представитель подписывает агентский договор.")
        self.assertTrue(absent_subject(q.lower(),[ordinary]))
        self.assertIsNone(absent_subject(q.lower(),[ordinary,agency]))

    def test_conflicting_references_resolve_only_when_each_pair_exists(self):
        a=row("a","Процесс на севере","п. 2.3","Подписывает директор.")
        b=row("b","Процесс на юге","п. 5.1","Подписывает руководитель отдела.")
        q="Процесс на севере, п. 2.3 и Процесс на юге, п. 5.1"
        self.assertEqual([s["id"] for s in conflict_pair(q,[a,b])],["a","b"])
        self.assertEqual(conflict_pair(q.replace("5.1","5.2"),[a,b]),[])
