"""Query-only configuration. Original text stays available for intent and audit."""
import re

DEFAULT_IGNORE = ["пожалуйста","подскажите","скажите","коллеги"]
PROTECTED = set("не ни без кроме только до после если или кто когда сколько где можно нельзя обязательно запрещено".split())


def ignore_words(db):
    return [r["word"] for r in db.rows("SELECT word FROM ignore_words ORDER BY word")]


def query_text(text, ignored):
    tokens = re.findall(r"[a-zа-я0-9]+",text.casefold().replace("ё","е"))
    return " ".join(w for w in tokens if w not in ignored)
