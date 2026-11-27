"""Bounded per-worker ranking cache; the controller changes revision on corpus writes."""
from collections import OrderedDict
from threading import Lock
from neural.search import rank

_cache = OrderedDict()
_lock = Lock()


def search(question, rows, revision, scope):
    cache_key = (revision, scope, question)
    with _lock:
        if cache_key in _cache:
            _cache.move_to_end(cache_key)
            return _cache[cache_key]
    result = rank(question, rows)
    with _lock:
        _cache[cache_key] = result
        if len(_cache) > 64:
            _cache.popitem(last=False)
    return result
