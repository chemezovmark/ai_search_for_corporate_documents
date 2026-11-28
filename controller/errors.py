import binascii
import logging
import sqlite3
import zipfile
from xml.etree.ElementTree import ParseError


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


def error_details(e):
    if isinstance(e,Error):
        status,msg=e.code,e.msg
    elif isinstance(e,(ValueError,KeyError,zipfile.BadZipFile,ParseError,binascii.Error)):
        status,msg=400,"Проверьте данные и формат файла."
    elif isinstance(e,sqlite3.IntegrityError) or getattr(e,"sqlstate","") in ("23505","23503"):
        status,msg=409,"Запись уже существует или источник изменился."
    else:
        logging.error("request_failed %s",type(e).__name__)
        status,msg=503,"Сервис временно недоступен. Повторите запрос."
    return status,msg
