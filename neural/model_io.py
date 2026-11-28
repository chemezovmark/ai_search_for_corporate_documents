"""Stop an outstanding Ollama request when the search controller disconnects."""
import json
import multiprocessing
import select
from contextvars import ContextVar
from urllib.request import Request, urlopen

peer_socket = ContextVar("inference_peer", default=None)
cancellable = ContextVar("cancellable_search", default=False)


class Disconnected(Exception):
    pass


def _fetch(pipe, url, data, headers, timeout):
    try:
        with urlopen(Request(url, data, headers), timeout=timeout) as response:
            pipe.send((True, json.load(response)))
    except (OSError, ValueError) as exc:
        pipe.send((False, str(exc)))
    finally:
        pipe.close()


def model_json(req, timeout, opener=urlopen):
    peer = peer_socket.get()
    if peer is None:
        with opener(req, timeout=timeout) as response:
            return json.load(response)
    # The private Gunicorn service on Linux exposes its connected socket.
    # The controller closes it when it terminates the cancelled search process.
    watch = select.poll()
    watch.register(peer, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
    if watch.poll(0):
        raise Disconnected()
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_fetch, args=(sender, req.full_url, req.data, req.headers, timeout))
    try:
        child.start()
        sender.close()
        while not receiver.poll(.15):
            if watch.poll(0):
                raise Disconnected()
        ok, value = receiver.recv()
        if not ok:
            raise OSError(value)
        return value
    finally:
        receiver.close()
        sender.close()
        if child.pid is not None:
            if child.is_alive():
                child.terminate()
            child.join()
            child.close()
