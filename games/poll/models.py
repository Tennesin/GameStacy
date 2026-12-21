"""Формат сценария опроса: чтение и запись JSON, разбор списка участников, проверка.
Про Discord и БД ничего не знает. Этим модулем пользуются и редактор на ПК, и сервер."""
import base64
import binascii
import json
import re
import unicodedata
from dataclasses import dataclass, field

from .rules import (
    POLL_BG_MAX_BYTES, POLL_EMOJI_MAX, POLL_MAX_CANDIDATES, POLL_RESERVED_NAMES, POLL_ROLE_PREFIXES,
    POLL_SCRIPT_NAME_MAX, POLL_TEXT_MAX, POLL_TITLE_MAX,
)

FORMAT_VERSION = 1
MIN_SNOWFLAKE = 10 ** 16               # ID Discord: 17 и более цифр
_NAME_RE = re.compile(r"^[\w\-]{1,%d}$" % POLL_SCRIPT_NAME_MAX)
_CUSTOM_EMOJI_RE = re.compile(r"^<a?:\w{2,32}:\d{17,20}>$")     # эмодзи сервера: <:имя:ID>

class PollFormatError(ValueError):
    """Файл сценария повреждён или записан не в том формате."""

def _is_id(token: str) -> bool:
    return token.isascii() and token.isdigit() and len(token) >= 17

def parse_participants(text) -> tuple:
    """«123… role:456… 789…» -> (ID пользователей, ID ролей, текст ошибки или None).
    Разделители: пробел, запятая, точка с запятой, перенос строки. Повторы убираются."""
    users, roles = [], []
    for raw in re.split(r"[\s,;]+", str(text or "").strip()):
        if not raw:
            continue
        tok, is_role = raw.lower(), False
        for prefix in POLL_ROLE_PREFIXES:
            if tok.startswith(prefix):
                tok, is_role = tok[len(prefix):], True
                break
        if not _is_id(tok):
            return [], [], (f"«{raw}» не похоже на ID (нужно 17 и более цифр). "
                            "Роль пишется так: role:ID.")
        target = roles if is_role else users
        if int(tok) not in target:
            target.append(int(tok))
    return users, roles, None

def _to_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("yes", "y", "true", "1", "да")
    return bool(value)

def decode_background(text):
    """base64 фона -> байты картинки. Пусто или повреждено - None."""
    if not text:
        return None
    try:
        return base64.b64decode(str(text), validate=True)
    except (binascii.Error, ValueError):
        return None

def is_valid_emoji(text: str) -> bool:
    """Обычный эмодзи (сам символ) или эмодзи сервера в виде <:имя:ID>. Текст вроде «:fire:» не годится."""
    if _CUSTOM_EMOJI_RE.match(text):
        return True
    if len(text) > POLL_EMOJI_MAX or any(c.isspace() or (c.isalpha() and c != "ℹ") for c in text):
        return False
    return any(unicodedata.category(c) == "So" or c in "\ufe0f\u20e3" for c in text)

@dataclass
class PollScript:
    script: str = ""                                   # имя сценария для консоли
    title: str = ""                                    # название опроса (попадает на картинку)
    text: str = ""                                     # текст опроса
    anonymous: bool = True
    users: list = field(default_factory=list)          # ID участников-людей
    roles: list = field(default_factory=list)          # ID ролей (раскрываются при запуске)
    background: str = ""                               # необязательный фон итоговой картинки: JPEG в base64
    emoji: str = ""                                    # значок в заголовке; пусто - стандартный

    def participants_text(self) -> str:
        """Список участников одной строкой (для поля в редакторе)."""
        return " ".join([str(u) for u in self.users] + [f"role:{r}" for r in self.roles])

    def validate_fields(self) -> list:
        """Ошибки в имени, названии, тексте, значке и фоне (без списка участников)."""
        errors = []
        if not _NAME_RE.match(self.script or ""):
            errors.append(f"Имя сценария: от 1 до {POLL_SCRIPT_NAME_MAX} символов, только буквы, цифры, "
                          "«_» и «-» (без пробелов).")
        elif self.script.lower() in POLL_RESERVED_NAMES:
            errors.append(f"Имя «{self.script}» зарезервировано командой -poll. Выберите другое.")
        title = (self.title or "").strip()
        if not title:
            errors.append("У опроса нет названия.")
        elif len(title) > POLL_TITLE_MAX:
            errors.append(f"Название длиннее {POLL_TITLE_MAX} символов.")
        text = (self.text or "").strip()
        if not text:
            errors.append("У опроса нет текста.")
        elif len(text) > POLL_TEXT_MAX:
            errors.append(f"Текст длиннее {POLL_TEXT_MAX} символов.")
        if self.emoji and not is_valid_emoji(self.emoji):
            errors.append("Значок заголовка: вставьте сам эмодзи или код эмодзи сервера вида <:имя:ID>.")
        if self.background:
            raw = decode_background(self.background)
            if raw is None:
                errors.append("Фон повреждён: загрузите картинку заново.")
            elif len(raw) > POLL_BG_MAX_BYTES:
                errors.append(f"Фон тяжелее {POLL_BG_MAX_BYTES // 1000} КБ: загрузите картинку заново.")
        return errors

    def validate_participants(self) -> list:
        """Ошибки в списке участников."""
        if not self.users and not self.roles:
            return ["Не указано ни одного участника или роли."]
        errors = []
        if any(x < MIN_SNOWFLAKE for x in self.users + self.roles):
            errors.append("В списке есть значение, которое не похоже на ID Discord (нужно 17 и более цифр).")
        if len(self.users) > POLL_MAX_CANDIDATES:
            errors.append(f"Участников-людей больше {POLL_MAX_CANDIDATES}: это предел одного опроса.")
        return errors

    def validate(self) -> list:
        """Список всех ошибок (пустой - сценарий годный)."""
        return self.validate_fields() + self.validate_participants()

    def to_dict(self) -> dict:
        data = {"format": FORMAT_VERSION, "script": self.script, "title": self.title, "text": self.text,
                "anonymous": bool(self.anonymous), "users": list(self.users), "roles": list(self.roles)}
        if self.emoji:                                 # пустые необязательные поля не пишутся
            data["emoji"] = self.emoji
        if self.background:
            data["background"] = self.background
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=1)

    @classmethod
    def from_dict(cls, data) -> "PollScript":
        """Проверяет только устройство файла. Смысл (длины, пустота) проверяет validate()."""
        if not isinstance(data, dict):
            raise PollFormatError("Сценарий должен быть объектом JSON.")
        if data.get("format") != FORMAT_VERSION:
            raise PollFormatError(f"Неизвестная версия формата сценария: {data.get('format')!r}.")
        ids = {}
        for key in ("users", "roles"):
            raw = data.get(key, [])
            if not isinstance(raw, list):
                raise PollFormatError(f"Поле {key} должно быть списком.")
            try:
                ids[key] = list(dict.fromkeys(int(x) for x in raw))
            except (TypeError, ValueError):
                raise PollFormatError(f"В поле {key} есть значение, которое не является ID.")
        return cls(script=str(data.get("script") or "").strip(), title=str(data.get("title") or "").strip(),
                   text=str(data.get("text") or "").strip(), anonymous=_to_bool(data.get("anonymous", True)),
                   users=ids["users"], roles=ids["roles"],
                   background=str(data.get("background") or "").strip(),
                   emoji=str(data.get("emoji") or "").strip())

    @classmethod
    def from_json(cls, text: str) -> "PollScript":
        try:
            data = json.loads(text)
        except ValueError as e:
            raise PollFormatError(f"Файл не похож на JSON: {e}")
        return cls.from_dict(data)