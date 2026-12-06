"""Типы HTTP и разбор входных форм."""
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from . import research as research
from . import repository_service
from .security import (ANONYMOUS_SECONDS)

STATIC = Path(__file__).parent / "static"
LANGUAGES = {'Другой','Rust','Python','Go','JavaScript','TypeScript','C','C++','Java','Markdown','Shell','HTML','CSS','SQL'}
MAX_BODY = 600 * 1024
REPO_SELECT = repository_service.REPO_SELECT
HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?\Z", re.I)


class HTTPError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


@dataclass
class Context:
    user: object = None
    session: str = ""
    csrf: str = ""
    new_cookie: str = ""
    origin: str = "http://127.0.0.1:8766"
    cookie_age: int = ANONYMOUS_SECONDS


@dataclass
class Response:
    body: str | bytes = ""
    status: str = "200 OK"
    headers: tuple = ()
    mime: str = "text/html; charset=utf-8"

    @classmethod
    def redirect(cls, location):
        return cls(status="303 See Other", headers=(("Location", location),))


def first(params, key, default=""):
    return params.get(key, [default])[0]


def parse_form(env):
    if env.get("CONTENT_TYPE", "").split(';')[0] != "application/x-www-form-urlencoded":
        raise HTTPError("415 Unsupported Media Type", "Неподдерживаемый тип формы")
    try:
        length = int(env.get("CONTENT_LENGTH") or "0")
    except ValueError:
        raise HTTPError("400 Bad Request", "Некорректная длина запроса")
    if not 0 <= length <= MAX_BODY:
        raise HTTPError("413 Payload Too Large", "Слишком большой запрос")
    try:
        raw = env["wsgi.input"].read(length)
        if len(raw) != length:
            raise ValueError("Incomplete form")
        return parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=20)
    except (UnicodeError, ValueError):
        raise HTTPError("400 Bad Request", "Некорректная форма")
