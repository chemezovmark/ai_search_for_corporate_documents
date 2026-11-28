"""Suggested groups for the reviewer and explicitly approved FAQ formulations."""
import re
from collections import defaultdict

from neural.retrieval import tokens
from neural.search import END


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def signature(text):
    return tuple(END.sub("", w) if len(w) > 4 else w for w in normalized(text).split()
                 if w not in ("пожалуйста", "подскажите", "скажите"))


def approved(db, question, scope):
    sql = """SELECT f.answer,f.quality,p.id,p.doc,p.ref,p.quote,d.name FROM faq f
             JOIN parts p ON f.part=p.id JOIN docs d ON d.id=p.doc WHERE f.id=?"""
    phrase = db.one("SELECT faq FROM faq_phrases WHERE question=?", (normalized(question),))
    if not phrase:
        sig = signature(question)
        matches = {r["faq"] for r in db.rows("SELECT * FROM faq_phrases") if signature(r["question"]) == sig}
        if len(matches) != 1:
            return None
        phrase = {"faq": matches.pop()}
    row = db.one(sql, (phrase["faq"],))
    return row if row and (not scope or row["doc"] == scope) else None


def aliases_by_faq(db):
    groups = defaultdict(list)
    for r in db.rows("""SELECT v.* FROM faq_phrases v JOIN faq f ON v.faq=f.id
                        WHERE v.question<>f.question ORDER BY v.question"""):
        groups[r["faq"]].append(r["question"])
    return groups


def similar_questions(question, candidates):
    def features(q):
        text = normalized(q)
        guards = re.findall(r"\b(?:не|нельзя|без|после|до|кроме|только|если|\d+)\b", text)
        return set(tokens(text)), sorted(guards)
    target, conditions = features(question)
    scores = []
    for row in candidates:
        terms, guards = features(row["question"])
        overlap = len(terms & target)
        if conditions == guards and overlap and (overlap >= 2 or terms == target):
            # The Dice score also admits a longer formulation that adds detail.
            score = 2 * overlap / (len(terms) + len(target))
            if score >= .58:
                scores.append((score, row))
    return [row for _, row in sorted(scores, key=lambda item: -item[0])[:12]]
