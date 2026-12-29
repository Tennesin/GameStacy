"""Чистая логика опроса: срок, кандидаты, листание, проверка голоса, подсчёт, победители.
Про Discord и БД ничего не знает."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from .rules import (
    POLL_DATE_FMT, POLL_DURATIONS, POLL_EXTEND_MAX_SECONDS, POLL_MAX_DAYS, POLL_MIN_SECONDS,
    POLL_PAGE_SIZE, POLL_SHORTEN_MIN_LEFT_SECONDS,
)

UTC = timezone.utc

DURATION_HELP = ("1m, 1h, 6h, 1d, 3d, 7d или точная дата в виде дд.мм.гггг чч:мм (по Ташкенту), "
                 "например 25.12.2026 18:00")

@dataclass(frozen=True)
class Candidate:
    uid: int
    name: str                      # ник на сервере (снимок на момент запуска)
    username: str = ""             # оригинальный ник
    avatar_url: str = ""

# ---------- Срок ----------

def parse_duration(text: str, now: datetime, tz: tzinfo) -> tuple:
    """Пресет или точная дата -> (момент окончания в UTC, текст ошибки или None).
    now - текущее время (aware). Пробелы внутри даты нормализуются."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return None, "Не указан срок. Допустимо: " + DURATION_HELP + "."
    key = raw.lower()
    if key in POLL_DURATIONS:
        return now.astimezone(UTC) + timedelta(seconds=POLL_DURATIONS[key]), None
    try:
        local = datetime.strptime(raw, POLL_DATE_FMT).replace(tzinfo=tz)
    except ValueError:
        return None, f"Не понял срок «{raw}». Допустимо: " + DURATION_HELP + "."
    end = local.astimezone(UTC)
    now_utc = now.astimezone(UTC)
    if end < now_utc + timedelta(seconds=POLL_MIN_SECONDS):
        return None, "Дата окончания должна быть минимум на минуту позже текущего момента."
    if end > now_utc + timedelta(days=POLL_MAX_DAYS):
        return None, f"Дата окончания слишком далеко: не позже, чем через {POLL_MAX_DAYS} сут."
    return end, None

CHANGE_HELP = ("+3d или +12h (продлить), -2d или -6h (сократить) либо точная новая дата "
               "дд.мм.гггг чч:мм (по Ташкенту)")
_SHIFT_RE = re.compile(r"^([+-])(\d{1,4})([hd])$")

def parse_new_end(text: str, current: datetime, now: datetime, tz: tzinfo) -> tuple:
    """Новый срок идущего опроса -> (момент окончания в UTC, текст ошибки или None).
    current - нынешний срок окончания, now - текущее время (оба aware)."""
    raw = " ".join(str(text or "").split())
    current, now = current.astimezone(UTC), now.astimezone(UTC)
    if current <= now:
        return None, "Срок опроса уже вышел: изменить его нельзя."

    bad = f"Не понял срок «{raw}». Допустимо: {CHANGE_HELP}."
    match = _SHIFT_RE.match(raw.lower())
    if match:
        sign, amount, unit = match.groups()
        delta = timedelta(hours=int(amount)) if unit == "h" else timedelta(days=int(amount))
        end = current + delta if sign == "+" else current - delta
    else:
        try:
            end = datetime.strptime(raw, POLL_DATE_FMT).replace(tzinfo=tz).astimezone(UTC)
        except ValueError:
            return None, bad

    if end == current:
        return None, "Новый срок совпадает с текущим: менять нечего."
    if end < current and end < now + timedelta(seconds=POLL_SHORTEN_MIN_LEFT_SECONDS):
        hours = POLL_SHORTEN_MIN_LEFT_SECONDS // 3600
        return None, f"Нельзя сократить: до конца опроса должно оставаться не меньше {hours} ч."
    if end > current + timedelta(seconds=POLL_EXTEND_MAX_SECONDS):
        days = POLL_EXTEND_MAX_SECONDS // 86400
        return None, f"Нельзя продлить больше чем на {days} сут. от текущего срока."
    return end, None

# ---------- Участники ----------

def merge_participants(users: list, roles: list, members_by_role: dict, bot_ids=frozenset()) -> list:
    """Итоговый список ID людей: прямые ID, затем участники ролей. Без повторов и без ботов.
    members_by_role: {ID роли: [ID участников]}. Порядок: как в сценарии."""
    out, seen = [], set(bot_ids)
    for uid in list(users) + [m for r in roles for m in members_by_role.get(r, ())]:
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return out

def sort_candidates(items: list) -> list:
    """По алфавиту (ник на сервере), при равенстве по ID."""
    return sorted(items, key=lambda c: (c.name.casefold(), c.uid))

# ---------- Листание ----------

def page_slice(items: list, page: int, size: int = POLL_PAGE_SIZE) -> tuple:
    """(элементы страницы, номер страницы с нуля - зажатый в границы, число страниц)."""
    size = max(1, size)
    pages = max(1, -(-len(items) // size))
    page = max(0, min(int(page), pages - 1))
    return items[page * size:(page + 1) * size], page, pages

def has_prev(page: int) -> bool:
    return page > 0

def has_next(page: int, pages: int) -> bool:
    return page < pages - 1

# ---------- Голос ----------

def selectable(candidates: list, voter_id: int) -> list:
    """Кандидаты, которых этот человек может выбрать (себя выбрать нельзя)."""
    return [c for c in candidates if c.uid != voter_id]

def check_vote(voter_id: int, target_id: int, candidate_ids, already_voted: bool) -> str:
    """'ok' / 'voted' (уже голосовал) / 'self' (за себя нельзя) / 'unknown' (такого кандидата нет)."""
    if already_voted:
        return "voted"
    if target_id == voter_id:
        return "self"
    if target_id not in candidate_ids:
        return "unknown"
    return "ok"

# ---------- Итоги ----------

def plural_votes(n: int) -> str:
    if 11 <= n % 100 <= 14:
        return "голосов"
    return {1: "голос", 2: "голоса", 3: "голоса", 4: "голоса"}.get(n % 10, "голосов")

def percent_text(votes: int, total: int) -> str:
    """«42,9%»; при нулевом итоге «0%»."""
    if total <= 0:
        return "0%"
    return f"{votes * 100 / total:.1f}".replace(".0", "").replace(".", ",") + "%"

def winners_of(counts: dict) -> list:
    """ID победителей: все, у кого максимум голосов (при ничьей несколько). Нет голосов - пусто."""
    top = max(counts.values(), default=0)
    if top <= 0:
        return []
    return sorted(uid for uid, n in counts.items() if n == top)

def voted_ranking(candidates: list, counts: dict) -> list:
    """[(место, Candidate, голосов)] - все, у кого есть хотя бы один голос: по убыванию голосов,
    внутри равенства по алфавиту. При равенстве голосов место общее (1, 1, 3)."""
    got = sorted((c for c in candidates if counts.get(c.uid, 0) > 0),
                 key=lambda c: (-counts[c.uid], c.name.casefold(), c.uid))
    out, place, prev = [], 0, None
    for number, c in enumerate(got, start=1):
        votes = counts[c.uid]
        if votes != prev:
            place, prev = number, votes
        out.append((place, c, votes))
    return out

def summary(counts: dict) -> dict:
    """{'total': всего голосов, 'top': голосов у победителя(ей), 'winners': [ID], 'percent': строка}."""
    total = sum(counts.values())
    win = winners_of(counts)
    top = counts[win[0]] if win else 0
    return {"total": total, "top": top, "winners": win, "percent": percent_text(top, total)}

def each_votes(n: int) -> str:
    """«по 1 голосу», «по 2 голоса», «по 5 голосов» (для ничьей)."""
    if n % 10 == 1 and n % 100 != 11:
        return f"по {n} голосу"
    return f"по {n} {plural_votes(n)}"

def chunk_lines(lines: list, limit: int) -> list:
    """Склеивает строки в сообщения не длиннее limit. Одна слишком длинная строка режется на части."""
    out, cur = [], ""
    for line in lines:
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if not cur:
            cur = line
        elif len(cur) + 1 + len(line) <= limit:
            cur += "\n" + line
        else:
            out.append(cur)
            cur = line
    if cur:
        out.append(cur)
    return out