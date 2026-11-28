"""Query-only configuration. Original text stays available for intent and audit."""
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from functools import lru_cache

from neural.search import STOP

DEFAULT_IGNORE = ["пожалуйста","подскажите","скажите","коллеги"]
PROTECTED = set("не ни без кроме только до после если или кто когда сколько где можно нельзя обязательно запрещено".split())

_DOC_FORMS = {"доки": "документы", "доков": "документов", "докам": "документам",
              "доками": "документами", "доках": "документах"}


def expand_shorthand(text):
    text = re.sub(r"\b(?:доки|доков|докам|доками|доках)\b",
                  lambda match: _DOC_FORMS[match[0].lower()], text, flags=re.I)
    return re.sub(r"\bслед(?:\.\s*|\s+)(?=этап\w*\b)", "следующий ", text, flags=re.I)


_WORD = re.compile(r"\b\w+\b")
_SKIP = PROTECTED | STOP | set(DEFAULT_IGNORE) | {"нужно", "должно", "нельзя", "никто", "нет"}
_ENDING = re.compile(r"(?:иями|ами|ями|ого|его|ому|ему|ыми|ими|ый|ий|ая|яя|ую|юю|ое|ее|ых|их|ые|ие|ой|ым|им|ом|ем|ов|ам|ах|ям|ях|а|я|е|ы|и|у|ю)$")


def _form_family(word):
    # E.g. «задание/задания» and «спецификация/спецификацию».
    noun = re.fullmatch(r"(.+(?:ни|ци))(?:я|и|е|ю|й|ей|ям|ях|ями|ем)", word)
    return noun[1] if noun else _ENDING.sub("", word)


@lru_cache(maxsize=2)
def _vocabulary(passages):
    """Cache by the actual scoped texts, including replacements and deletions."""
    counts = Counter()
    before, after = defaultdict(set), defaultdict(set)
    for passage in passages:
        for phrase in re.split(r"[^\w \t]+", passage.casefold().replace("ё", "е")):
            words = phrase.split()
            counts.update(words)
            for left, right in zip(words, words[1:]):
                before[right].add(left)
                after[left].add(right)
    return sorted(counts), counts, before, after


def _context_score(neighbor, observed):
    if len(neighbor) < 3 or neighbor in _SKIP:
        return 0
    if neighbor in observed:
        return 2
    return int(any(word.startswith(neighbor) for word in observed))


def corpus_shorthand(text, rows, ignored=()):
    """Expand attested Russian truncations. A dotted ambiguity can be resolved in chat."""
    matches = list(_WORD.finditer(text))
    words = [m[0].casefold().replace("ё", "е") for m in matches]
    edits = []
    vocab = None
    for index, match in enumerate(matches):
        prefix = words[index]
        if (prefix in _SKIP or prefix in ignored or match[0].isupper()
                or not re.fullmatch(r"[а-я]{3,16}", prefix)
                or text[:match.start()].endswith(("-", "/", "@"))
                or text[match.end():].startswith(("-", "/", "@"))):
            continue
        dotted = text[match.end():].startswith(".")
        if not dotted and prefix[-1] in "аеёиоуыэюя":
            continue
        if vocab is None:
            passages = tuple(dict.fromkeys(p[field] for p in rows for field in ("heading", "quote")))
            vocab = _vocabulary(passages)
        terms, counts, before, after = vocab
        # A final full stop can follow a complete word (e.g. «акт.»).
        if prefix in counts:
            continue
        left = words[index-1] if index and text[matches[index-1].end():match.start()].strip() in ("", ".") else ""
        right = words[index+1] if index+1 < len(words) and text[match.end():matches[index+1].start()].strip() in ("", ".") else ""
        candidates = terms[bisect_left(terms, prefix):bisect_left(terms, prefix + "\uffff")]
        scores = {w: _context_score(left, before.get(w, ())) + _context_score(right, after.get(w, ()))
                  for w in candidates if w.isalpha()}
        best = max(scores.values(), default=0)
        if not scores or (not dotted and not best):
            continue
        forms = sorted((w for w in scores if scores[w] == best), key=lambda w: (-counts[w], w))
        families = {}
        for form in forms:
            families.setdefault(_form_family(form), form)
        end = match.end() + int(dotted)
        if len(families) == 1:
            edits.append((match.start(), end, forms[0]))
        elif dotted:
            return text, (match.start(), end, list(families.values()))
    for start, end, replacement in reversed(edits):
        text = replace_abbreviation(text, start, end, replacement)
    return text, None


def replace_abbreviation(text, start, end, word):
    # Two abbreviations can be separated by just a dot (e.g. «тех.задание»).
    separator = " " if text[end:end+1].isalnum() else ""
    return text[:start] + word + separator + text[end:]


def ignore_words(db):
    return [r["word"] for r in db.rows("SELECT word FROM ignore_words ORDER BY word")]


def query_text(text, ignored):
    tokens = re.findall(r"[a-zа-я0-9]+",text.casefold().replace("ё","е"))
    return " ".join(w for w in tokens if w not in ignored)
