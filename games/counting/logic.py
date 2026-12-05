"""Чистая логика «Счётчика чисел»."""
import re
from collections import defaultdict
from typing import Optional

from . import rules as R

# «58», «58 - текст», «58-текст», «58 – текст», «58 — текст». Число без ведущих нулей.
COUNT_RE = re.compile(
    r"^\s*([1-9]\d{0,%d})\s*(?:[-–—]\s*(.*?))?\s*$" % (R.COUNTING_MAX_DIGITS - 1), re.S)

def parse_count(text: str) -> Optional[tuple]:
    """(число, комментарий) или None, если сообщение не похоже на попытку счёта."""
    m = COUNT_RE.match(text or "")
    if not m:
        return None
    return int(m.group(1)), (m.group(2) or "").strip()

def check_move(last_number: int, last_user, uid: int, number: int) -> str:
    """'ok' - принято; 'same_user' - тот же человек подряд; 'wrong' - не то число."""
    if last_user is not None and uid == last_user:
        return "same_user"
    if number != last_number + 1:
        return "wrong"
    return "ok"

def fmt_num(n: int) -> str:
    return f"{n:,}".replace(",", " ")

def render(template: str, **values) -> str:
    """Подстановка меток {n}, {user}, {need}, {count}. Числа красиво делятся пробелами."""
    for key, value in values.items():
        text = fmt_num(value) if isinstance(value, int) else str(value)
        template = template.replace("{" + key + "}", text)
    return template

def pick_special(n: int) -> Optional[str]:
    """Шаблон особого сообщения для красивого числа или None."""
    if n in R.MY_LIST:
        return R.MY_LIST[n]
    s = str(n)
    for ending, text in R.SPECIAL_ENDINGS.items():
        if s.endswith(ending):
            return text
    for step, text in R.ROUND_STEPS:
        if n % step == 0:
            return text
    if len(s) >= R.COUNTING_REPDIGIT_MIN_LEN and len(set(s)) == 1:
        return R.REPDIGIT_TEXT
    if n >= R.COUNTING_PALINDROME_MIN and len(s) >= 5 and s == s[::-1]:
        return R.PALINDROME_TEXT
    if n >= R.COUNTING_MIRROR_MIN and len(s) == 4 and s == s[::-1] and s[0] != s[1]:
        return R.MIRROR_TEXT                 # abba: первая цифра не равна второй (иначе это aaaa)
    return None

# ---------- Личные числа, пасхалки, поздравления ----------

def personal_number(uid: int, n: int, guild_id=None) -> Optional[str]:
    """Личное сообщение для пары (человек, число). Запись с ID сервера приоритетнее общей."""
    common = None
    for item in R.COUNTING_PERSONAL:
        try:
            p_uid, p_num, text = int(item[0]), int(item[1]), str(item[2])
            p_gid = int(item[3]) if len(item) > 3 and item[3] is not None else None
        except (TypeError, ValueError, IndexError):
            continue                          # битая запись пропускается
        if p_uid != uid or p_num != n:
            continue
        if p_gid is None:
            common = common or text
        elif p_gid == guild_id:
            return text
    return common

def pick_message(n: int, uid: int, guild_id=None) -> Optional[str]:
    """Шаблон сообщения к принятому числу: сначала личное число, потом красивое."""
    return personal_number(uid, n, guild_id) or pick_special(n)

def is_egg(n: int, template: Optional[str]) -> bool:
    """Считается ли число пасхалкой для статистики (template - результат pick_message)."""
    return template is not None and n not in R.COUNTING_EGG_EXCLUDE

def milestone_text(count: int) -> Optional[str]:
    """Поздравление за личное число введённых чисел или None."""
    if count in R.COUNTING_MILESTONES:
        return R.COUNTING_MILESTONES[count]
    every = R.COUNTING_MILESTONE_EVERY
    if every and count > 0 and count % every == 0:
        return R.COUNTING_MILESTONE_EVERY_TEXT
    return None

# ---------- Проверка истории (для обратной загрузки) ----------

class Replayer:
    """Прогоняет историю канала теми же правилами, что и живой бот, и собирает пасхалки.
    Первое число в истории принимается как точка отсчёта (канал мог начать не с 1
    или счёт мог быть выставлен вручную); дальше действует обычная проверка."""

    def __init__(self, guild_id: int):
        self.guild_id = guild_id
        self.last_number: Optional[int] = None
        self.last_user: Optional[int] = None
        self.accepted = 0
        self.rejected = 0                       # попытки счёта, которые бот бы отклонил
        self.hits: list = []                    # (message_id, uid, число) пасхалок
        self.per_user: dict = defaultdict(int)  # uid -> принято чисел

    def feed(self, message_id: int, uid: int, content: str):
        parsed = parse_count(content or "")
        if parsed is None:
            return
        number = parsed[0]
        if self.last_number is None:
            verdict = "ok"
        else:
            verdict = check_move(self.last_number, self.last_user, uid, number)
        if verdict != "ok":
            self.rejected += 1
            return
        self.last_number, self.last_user = number, uid
        self.accepted += 1
        self.per_user[uid] += 1
        if is_egg(number, pick_message(number, uid, self.guild_id)):
            self.hits.append((message_id, uid, number))