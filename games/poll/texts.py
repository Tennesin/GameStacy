"""Тексты опроса для игроков. Числа берутся из rules.py. Про Discord и БД ничего не знает."""
from core.players import esc
from .logic import chunk_lines, each_votes, percent_text, plural_votes, summary
from .rules import POLL_CONFIRM_SECONDS, POLL_DEFAULT_EMOJI, POLL_MESSAGE_LIMIT, POLL_PAGE_SIZE

CLOSED_TEXT = "Этот опрос уже завершён."
VOTED_TEXT = "Вы уже проголосовали: изменить голос нельзя."
NOBODY_TEXT = "Выбирать не из кого: единственный кандидат в этом опросе - вы сами."
TIMEOUT_TEXT = "⌛ Время вышло, ничего не выбрано. Нажмите «Голосовать» ещё раз."
CANCEL_TEXT = "Голосование отменено. Нажмите «Голосовать», когда будете готовы."

ANON_NOTE = "🔒 Опрос анонимный: никто не узнает, кто за кого проголосовал."
OPEN_NOTE = "👁 Опрос открытый: в итогах будет видно, кто за кого проголосовал."
HOW_TO = ("Нажмите «Голосовать». Голосовать за себя нельзя, изменить голос потом не получится.")

def header_emoji(g) -> str:
    """Значок заголовка по строке БД опроса."""
    return (g["emoji"] if "emoji" in g.keys() else None) or POLL_DEFAULT_EMOJI

def board_text(g, items: list, page: int, pages: int, voted: int, ends_ts: int) -> str:
    """Публичное сообщение опроса. g - строка БД; items - кандидаты текущей страницы."""
    lines = [f"## {header_emoji(g)} {g['title']}", g["body"], ""]
    status = g["status"]
    if status == "open":
        lines.append("👥 **Кандидаты**" + (f" · страница {page + 1} из {pages}" if pages > 1 else ""))
        first = page * POLL_PAGE_SIZE
        lines += [f"{first + n}. {esc(c.name)}" for n, c in enumerate(items, start=1)]
        lines += ["", f"Проголосовало: **{voted}**",
                  f"⏳ Опрос закончится <t:{ends_ts}:R> (<t:{ends_ts}:f>)",
                  ANON_NOTE if g["anonymous"] else OPEN_NOTE, HOW_TO]
    elif status == "closed":
        lines.append(f"🏁 Опрос завершён. Проголосовало: **{voted}**. Итоги отправлены сообщением ниже.")
    else:
        lines.append("⚠️ Опрос закрыт из-за технической ошибки.")
    return "\n".join(lines)[:POLL_MESSAGE_LIMIT]

def pick_text(title: str, emoji: str, page: int, pages: int) -> str:
    """Скрытое окно: выбор кандидата."""
    tail = f" (страница {page + 1} из {pages})" if pages > 1 else ""
    return (f"{emoji} **{title}**\nВыберите в списке, за кого вы голосуете{tail}. Себя выбрать нельзя. "
            f"Если ничего не нажимать {POLL_CONFIRM_SECONDS} с, окно закроется само.")

def confirm_text(title: str, emoji: str, name: str) -> str:
    """Скрытое окно: подтверждение."""
    return (f"{emoji} **{title}**\nВы голосуете за **{esc(name)}**.\n"
            "⚠️ Изменить голос потом будет нельзя. Подтвердить?")

def vote_answer(verdict: str, name: str) -> str:
    """Ответ игроку по итогу Storage.vote()."""
    if verdict == "ok":
        return f"✅ Ваш голос за **{esc(name)}** принят. Спасибо!"
    return {"voted": VOTED_TEXT,
            "closed": "Опрос уже завершён: голос не принят.",
            "self": "За себя голосовать нельзя.",
            "unknown": "Такого кандидата в этом опросе нет."}.get(verdict, "Голос не принят.")

def _name(names: dict, uid: int) -> str:
    return str(names.get(uid, uid))

def result_texts(poll_id: int, title: str, anonymous: bool, names: dict, counts: dict,
                 ballots: list, limit: int = POLL_MESSAGE_LIMIT) -> list:
    """Итоги опроса."""
    s = summary(counts)
    lines = [f"## 🏁 {title}", "Опрос завершён."]
    if not s["winners"]:
        lines.append("😴 Никто не проголосовал: победителя нет.")
    else:
        win = sorted(s["winners"], key=lambda u: (_name(names, u).casefold(), u))
        who = ", ".join(f"**{esc(_name(names, u))}**" for u in win)
        if len(win) == 1:
            lines.append(f"🏆 Победитель: {who} - {s['top']} {plural_votes(s['top'])} "
                         f"({s['percent']} от всех голосов)")
        else:
            lines.append(f"🏆 Ничья, победители: {who} - {each_votes(s['top'])} "
                         f"({s['percent']} от всех голосов у каждого)")
        lines.append(f"Всего проголосовало: {s['total']}")
    if not anonymous and ballots:
        by: dict = {}
        for _voter, voter_name, target in ballots:
            by.setdefault(target, []).append(esc(voter_name))
        lines += ["", "**Кто за кого проголосовал:**"]
        for target in sorted(by, key=lambda t: (-len(by[t]), _name(names, t).casefold(), t)):
            lines.append(f"**{esc(_name(names, target))}** - {len(by[target])}: " + ", ".join(by[target]))
    return chunk_lines(lines, limit)

def stats_line(s: dict, many: bool) -> str:
    """Строка под победителем на картинке: «5 голосов · 50%»; при ничьей «по 2 голоса · 40% у каждого».
    s - результат logic.summary()."""
    if many:
        return f"{each_votes(s['top'])} · {s['percent']} у каждого"
    return f"{s['top']} {plural_votes(s['top'])} · {s['percent']}"

def ranking_texts(title: str, ranking: list, limit: int = POLL_MESSAGE_LIMIT) -> list:
    """Полный список получивших голоса. ranking - результат logic.voted_ranking()."""
    total = sum(votes for _place, _c, votes in ranking)
    lines = [f"## 📊 {title}", f"Все, кто получил голоса (всего голосов: {total}):", ""]
    lines += [f"{place}. **{esc(c.name)}** - {votes} {plural_votes(votes)} ({percent_text(votes, total)})"
              for place, c, votes in ranking]
    return chunk_lines(lines, limit)