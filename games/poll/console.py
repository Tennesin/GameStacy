"""Консольные команды: -pollscript (список, импорт, удаление сценариев) и -poll (запуск, список, остановка)."""
from pathlib import Path

import discord

from config import TZ
from .logic import (
    CHANGE_HELP, DURATION_HELP, Candidate, merge_participants, parse_duration, parse_new_end,
)
from .models import PollFormatError, PollScript
from .rules import POLL_MAX_CANDIDATES
from .storage import Storage

SCRIPT_USAGE = ("Использование:\n"
                "  -pollscript list                 список сценариев\n"
                "  -pollscript import ПУТЬ_К_JSON   проверить и добавить (или обновить) сценарий\n"
                "                                   (путь полный, в кавычках или с прямыми слэшами)\n"
                "  -pollscript delete ИМЯ           удалить сценарий (идущие опросы это не затронет)")

POLL_USAGE = ("Использование:\n"
              "  -poll ИМЯ_СЦЕНАРИЯ ID_канала СРОК   запустить опрос\n"
              f"      СРОК: {DURATION_HELP}\n"
              "  -poll list                          идущие опросы\n"
              "  -poll stop ID_опроса                остановить опрос досрочно и объявить итоги\n"
              "  -poll ID_опроса time СРОК           изменить срок окончания идущего опроса\n"
              f"      СРОК: {CHANGE_HELP}\n"
              "  -poll ID_опроса remove ID_пользователя\n"
              "                                      снять голос человека (только открытый опрос)")

def _fmt(dt) -> str:
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M")

async def _get_channel(bot, cid: int):
    channel = bot.get_channel(cid)
    if channel is None:
        try:
            channel = await bot.fetch_channel(cid)
        except discord.HTTPException:
            return None
    return channel

# ---------- Участники ----------

async def expand_participants(guild: discord.Guild, script: PollScript) -> tuple:
    """Роли раскрываются в людей прямо сейчас. Боты и люди, которых нет на сервере, пропускаются.
    Возвращает (список Candidate, список строк-замечаний для консоли)."""
    notes = []
    if script.roles and not guild.chunked:
        try:
            await guild.chunk()
        except Exception as e:
            notes.append(f"⚠ Список участников загружен не полностью ({e}): состав ролей может быть неточным.")

    members, by_role, lost_roles = {}, {}, []
    for rid in script.roles:
        role = guild.get_role(rid)
        if role is None:
            lost_roles.append(rid)
            continue
        by_role[rid] = [m.id for m in role.members]
        for m in role.members:
            members[m.id] = m
    lost_users = []
    for uid in script.users:
        m = members.get(uid) or guild.get_member(uid)
        if m is None:
            try:
                m = await guild.fetch_member(uid)
            except discord.HTTPException:
                m = None
        if m is None:
            lost_users.append(uid)
        else:
            members[uid] = m

    bots = {uid for uid, m in members.items() if m.bot}
    ids = [u for u in merge_participants(script.users, script.roles, by_role, bots) if u in members]
    cands = [Candidate(u, members[u].display_name, members[u].name,
                       members[u].display_avatar.replace(size=256, format="png").url) for u in ids]

    if lost_roles:
        notes.append("⚠ Роли не найдены на сервере (пропущены): " + ", ".join(map(str, lost_roles)))
    if lost_users:
        shown = ", ".join(map(str, lost_users[:10])) + (" …" if len(lost_users) > 10 else "")
        notes.append(f"⚠ Нет на сервере (пропущены, всего {len(lost_users)}): {shown}")
    if bots:
        notes.append(f"ℹ Боты пропущены: {len(bots)}")
    return cands, notes

# ---------- -pollscript ----------

def console_pollscript(ctrl):
    async def handler(bot, args: list):
        if not args:
            print(SCRIPT_USAGE, flush=True)
            return
        sub = args[0].lower()
        if sub == "list":
            rows = ctrl.db.list_scripts()
            for r in rows:
                try:
                    s = PollScript.from_json(r["json"])
                    info = (f"«{s.title}» · {'анонимный' if s.anonymous else 'открытый'} · "
                            f"людей {len(s.users)}, ролей {len(s.roles)}")
                except PollFormatError:
                    info = "файл сценария повреждён"
                print(f"  {r['name']:<20} {info}", flush=True)
            print(f"Сценариев: {len(rows)}", flush=True)
        elif sub == "import" and len(args) >= 2:
            path = Path(" ".join(args[1:]).strip('"'))
            try:
                script = PollScript.from_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:                 # ValueError: PollFormatError и UnicodeDecodeError
                print(f"⚠ Не удалось прочитать сценарий: {e}", flush=True)
                return
            errors = script.validate()
            if errors:
                print(f"❌ Сценарий не принят. Ошибок: {len(errors)}", flush=True)
                for e in errors:
                    print(f"  • {e}", flush=True)
                return
            existed = ctrl.db.get_script(script.script) is not None
            sid = ctrl.db.import_script(script)
            print(f"✔ Сценарий «{script.script}» {'обновлён' if existed else 'добавлен'} (ID {sid}): "
                  f"людей {len(script.users)}, ролей {len(script.roles)}.", flush=True)
            print(f"  Запуск: -poll {script.script} ID_канала 1d", flush=True)
        elif sub == "delete" and len(args) >= 2:
            name = " ".join(args[1:])
            print("✔ Удалён." if ctrl.db.delete_script(name) else "⚠ Такого сценария нет.", flush=True)
        else:
            print(SCRIPT_USAGE, flush=True)
    return handler

# ---------- -poll ----------

def _poll_list(ctrl):
    rows = ctrl.db.active()
    for g in rows:
        pid = g["poll_id"]
        print(f"  #{pid:<4} «{g['title']}» · канал {g['channel_id']} · до {_fmt(Storage.ends_of(g))} · "
              f"проголосовало {ctrl.db.voted_count(pid)} (кандидатов: {len(ctrl.db.counts(pid))})", flush=True)
    print(f"Идущих опросов: {len(rows)}", flush=True)

async def _poll_stop(bot, ctrl, args: list):
    if len(args) != 2 or not args[1].isdigit():
        print(POLL_USAGE, flush=True)
        return
    pid = int(args[1])
    g = ctrl.db.get(pid)
    if g is None:
        print(f"⚠ Опроса #{pid} нет.", flush=True)
        return
    if g["status"] != "open":
        print(f"⚠ Опрос #{pid} уже закрыт.", flush=True)
        return
    ask = getattr(bot, "console_ask", None)
    if ask is None:
        print("⚠ Консоль не умеет задавать вопросы: обновите core/console.py.", flush=True)
        return
    answer = await ask(f"Остановить опрос #{pid} «{g['title']}» досрочно и объявить итоги? (yes/no): ")
    if answer.lower() != "yes":
        print("Отменено: опрос продолжается.", flush=True)
        return
    if await ctrl.close_poll(pid, "stopped"):
        print(f"✔ Опрос #{pid} остановлен, итоги отправлены.", flush=True)
    else:
        print(f"⚠ Опрос #{pid} уже был закрыт.", flush=True)

async def _poll_remove(bot, ctrl, args: list):
    """args: [ID_опроса, "remove", ID_пользователя]."""
    if len(args) != 3 or not (args[0].isdigit() and args[2].isdigit()):
        print(POLL_USAGE, flush=True)
        return
    pid, uid = int(args[0]), int(args[2])
    g = ctrl.db.get(pid)
    if g is None:
        print(f"⚠ Опроса #{pid} нет. Список идущих: -poll list", flush=True)
        return
    if g["status"] != "open":
        print(f"⚠ Опрос #{pid} уже закрыт: снять голос нельзя.", flush=True)
        return
    row = ctrl.db.ballot(pid, uid)
    if row is None:
        print(f"⚠ Пользователь {uid} в опросе #{pid} не голосовал.", flush=True)
        return
    ask = getattr(bot, "console_ask", None)
    if ask is None:
        print("⚠ Консоль не умеет задавать вопросы: обновите core/console.py.", flush=True)
        return

    print(f"Опрос #{pid} «{g['title']}»: пользователь {uid} голосовал.", flush=True)
    said_target = None
    if row["target_id"] is None:                       # выбор не записан: спрашиваем
        counts = ctrl.db.counts(pid)
        options = [c for c in ctrl.db.candidates(pid) if counts[c.uid] > 0 and c.uid != uid]
        if not options:
            print("⚠ Нет кандидатов, у которых можно снять этот голос.", flush=True)
            return
        for n, c in enumerate(options, start=1):
            print(f"  {n:>3}. {c.name} (@{c.username})", flush=True)
        answer = await ask("За кого он голосовал? Номер из списка (пусто - отмена): ")
        if not (answer.isdecimal() and 1 <= int(answer) <= len(options)):
            print("Отменено: голос остался.", flush=True)
            return
        chosen = options[int(answer) - 1]
        said_target = chosen.uid
        question = f"Снять один голос у «{chosen.name}» и разрешить голосовать заново? (yes/no): "
    else:
        question = "Снять этот голос и разрешить голосовать заново? (yes/no): "

    answer = await ask(question)
    if answer.lower() != "yes":
        print("Отменено: голос остался.", flush=True)
        return

    verdict = await ctrl.remove_vote(pid, uid, said_target)
    if verdict == "ok":
        print("✔ Голос снят. Пользователь может проголосовать заново.", flush=True)
    elif verdict == "closed":
        print(f"⚠ Пока ждали ответ, опрос #{pid} закрылся: голос не снят.", flush=True)
    else:
        print("⚠ Голос не снят: опрос изменился, пока ждали ответ.", flush=True)

async def _poll_time(bot, ctrl, args: list):
    """args: [ID_опроса, "time", СРОК...]."""
    if len(args) < 3 or not args[0].isdigit():
        print(POLL_USAGE, flush=True)
        return
    pid, text = int(args[0]), " ".join(args[2:])
    g = ctrl.db.get(pid)
    if g is None:
        print(f"⚠ Опроса #{pid} нет. Список идущих: -poll list", flush=True)
        return
    if g["status"] != "open":
        print(f"⚠ Опрос #{pid} уже закрыт: изменить срок нельзя.", flush=True)
        return
    current = Storage.ends_of(g)
    end, err = parse_new_end(text, current, bot.clock.now(), TZ)
    if err:
        print(f"⚠ {err}", flush=True)
        return
    ask = getattr(bot, "console_ask", None)
    if ask is None:
        print("⚠ Консоль не умеет задавать вопросы: обновите core/console.py.", flush=True)
        return

    action = "Продлить" if end > current else "Сократить"
    print(f"Опрос #{pid} «{g['title']}»", flush=True)
    print(f"  Сейчас заканчивается: {_fmt(current)} (Ташкент)", flush=True)
    print(f"  Будет заканчиваться:  {_fmt(end)} (Ташкент)", flush=True)
    answer = await ask(f"{action} опрос? (yes/no): ")
    if answer.lower() != "yes":
        print("Отменено: срок не изменён.", flush=True)
        return

    end, err = await ctrl.change_end(pid, text)
    if err:
        print(f"⚠ {err}", flush=True)
        return
    print(f"✔ Срок опроса #{pid} изменён: окончание {_fmt(end)}.", flush=True)

async def _poll_launch(bot, ctrl, args: list):
    if len(args) < 3 or not args[1].isdigit():
        print(POLL_USAGE, flush=True)
        return
    name, cid = args[0], int(args[1])
    row = ctrl.db.get_script(name)
    if row is None:
        names = ", ".join(r["name"] for r in ctrl.db.list_scripts()) or "список пуст"
        print(f"⚠ Сценария «{name}» нет. Есть: {names}. Добавить: -pollscript import ПУТЬ", flush=True)
        return
    try:
        script = PollScript.from_json(row["json"])
    except PollFormatError as e:
        print(f"⚠ Сценарий повреждён: {e}", flush=True)
        return
    errors = script.validate()
    if errors:
        print("⚠ Сценарий не проходит проверку:", flush=True)
        for e in errors:
            print(f"  • {e}", flush=True)
        return
    duration = " ".join(args[2:])
    end, err = parse_duration(duration, bot.clock.now(), TZ)
    if err:
        print(f"⚠ {err}", flush=True)
        return

    channel = await _get_channel(bot, cid)
    if channel is None or getattr(channel, "guild", None) is None or not hasattr(channel, "send"):
        print(f"⚠ Канал {cid} не найден, недоступен или в него нельзя писать.", flush=True)
        return
    guild = channel.guild
    if not channel.permissions_for(guild.me).send_messages:
        print("⚠ У бота нет права писать в этот канал.", flush=True)
        return

    cands, notes = await expand_participants(guild, script)
    if not cands:
        print("⚠ Кандидатов нет: опрос не открыт.", flush=True)
        for n in notes:
            print("  " + n, flush=True)
        return
    if len(cands) > POLL_MAX_CANDIDATES:
        print(f"⚠ Кандидатов {len(cands)}, а предел одного опроса - {POLL_MAX_CANDIDATES}. Опрос не открыт.",
              flush=True)
        return

    print(f"Опрос «{script.title}» (сценарий {script.script})", flush=True)
    print(f"  Сервер: «{guild.name}», канал: #{getattr(channel, 'name', cid)}", flush=True)
    print(f"  Окончание: {_fmt(end)} (Ташкент)", flush=True)
    print(f"  Анонимный: {'да' if script.anonymous else 'нет (в итогах будет «кто за кого»)'}", flush=True)
    print(f"  Кандидатов: {len(cands)}", flush=True)
    for n in notes:
        print("  " + n, flush=True)
    if len(cands) == 1:
        print("  ⚠ Кандидат один: он сам проголосовать не сможет, остальные выбирают из одного.", flush=True)

    ask = getattr(bot, "console_ask", None)
    if ask is None:
        print("⚠ Консоль не умеет задавать вопросы: обновите core/console.py.", flush=True)
        return
    answer = await ask("Опубликовать опрос? Он публичный и необратимый. (yes/no): ")
    if answer.lower() != "yes":
        print("Отменено: опрос не опубликован.", flush=True)
        return

    end, err = parse_duration(duration, bot.clock.now(), TZ)       # пока ждали ответ, время ушло вперёд
    if err:
        print(f"⚠ {err}", flush=True)
        return
    try:
        pid = await ctrl.launch(channel, script, end, cands)
    except discord.HTTPException as e:
        print(f"⚠ Discord отклонил запуск (HTTP {e.status}): {e.text}", flush=True)
        return
    print(f"✔ Опрос #{pid} открыт: «{guild.name}» -> #{getattr(channel, 'name', cid)}, "
          f"кандидатов {len(cands)}, окончание {_fmt(end)}.", flush=True)
    print(f"  Досрочно остановить: -poll stop {pid}", flush=True)

def console_poll(ctrl):
    async def handler(bot, args: list):
        if not args:
            print(POLL_USAGE, flush=True)
            return
        sub = args[0].lower()
        if sub == "list":
            _poll_list(ctrl)
        elif sub == "stop":
            await _poll_stop(bot, ctrl, args)
        elif len(args) >= 2 and args[1].lower() == "remove":
            await _poll_remove(bot, ctrl, args)
        elif len(args) >= 2 and args[1].lower() == "time":
            await _poll_time(bot, ctrl, args)
        else:
            await _poll_launch(bot, ctrl, args)
    return handler