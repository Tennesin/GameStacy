"""Контроллер рулетки ролей: запуск из консоли, выдача случайной роли, список выданных ролей,
восстановление кнопок. Роли и набор текстов хранятся в базе вместе с рулеткой."""
import asyncio
import json
import logging
import random
import re

import discord

from core.locks import LockMap
from core.players import esc
from .rules import DEFAULT_PRESET, ONE_USER_LIMIT, PRESETS, get_texts
from .storage import Storage
from .views import RouletteView

log = logging.getLogger("stacy.roles")

NO_PINGS = discord.AllowedMentions.none()
LIST_LIMIT = 1990                  # лимит Discord 2000 символов на сообщение
PURGE_DAYS = 30

USAGE = ("Использование:\n"
         "  -roulette ID_сервера ID_канала --roles ID_роли1, ID_роли2 ID_роли3 [--text НАБОР]\n"
         "      открыть рулетку ролей в канале. Роли можно писать через запятую и/или пробел.\n"
         "      --text: набор текстов из games/role_roulette/rules.py (по умолчанию default).")

def _roles_of(row) -> list:
    try:
        return [int(x) for x in json.loads(row["roles"] or "[]")]
    except (ValueError, TypeError):
        return []

class RouletteController:
    def __init__(self, bot, storage: Storage):
        self.bot = bot
        self.db = storage
        self.locks = LockMap()
        self._warned_members: set = set()

    # ==================== Запуск (консоль) ====================

    @staticmethod
    def parse_args(args: list):
        """-> (ID сервера, ID канала, [ID ролей], набор текстов). Бросает ValueError с понятным текстом."""
        if len(args) < 2 or not (args[0].isdigit() and args[1].isdigit()):
            raise ValueError("Нужны ID сервера и ID канала.\n" + USAGE)
        gid, cid = int(args[0]), int(args[1])
        roles: list = []
        preset = DEFAULT_PRESET
        i, rest = 0, args[2:]
        while i < len(rest):
            key = rest[i].lower()
            if key == "--roles":
                i += 1
                got = False
                while i < len(rest) and not rest[i].startswith("--"):
                    for tok in re.split(r"[,\s]+", rest[i]):
                        if not tok:
                            continue
                        if not tok.isdigit():
                            raise ValueError(f"«{tok}» не похоже на ID роли (нужны только цифры).")
                        if int(tok) not in roles:
                            roles.append(int(tok))
                    got = True
                    i += 1
                if not got:
                    raise ValueError("После --roles нужен хотя бы один ID роли.")
            elif key == "--text":
                if i + 1 >= len(rest) or rest[i + 1].startswith("--"):
                    raise ValueError("После --text нужно имя набора текстов.")
                preset = rest[i + 1]
                i += 2
            else:
                raise ValueError(f"Не понял аргумент: {rest[i]}\n" + USAGE)
        if not roles:
            raise ValueError("Не указаны роли: добавьте --roles ID_роли1 ID_роли2 ...")
        if preset not in PRESETS:
            raise ValueError(f"Набора текстов «{preset}» нет. Доступно: {', '.join(PRESETS)}.")
        return gid, cid, roles, preset

    async def console_launch(self, args: list):
        try:
            gid, cid, role_ids, preset = self.parse_args(args)
        except ValueError as e:
            print(f"⚠ {e}", flush=True)
            return

        guild = self.bot.get_guild(gid)
        if guild is None:
            print(f"⚠ Сервер {gid} не найден среди серверов бота.", flush=True)
            return
        channel = guild.get_channel_or_thread(cid)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(cid)
            except discord.HTTPException:
                print(f"⚠ Канал {cid} не найден или нет доступа.", flush=True)
                return
        if getattr(channel, "guild", None) is None or channel.guild.id != gid:
            print(f"⚠ Канал {cid} находится не на сервере {gid}.", flush=True)
            return
        if not hasattr(channel, "send"):
            print("⚠ В этот канал нельзя отправлять сообщения.", flush=True)
            return
        if not channel.permissions_for(guild.me).send_messages:
            print("⚠ У бота нет права писать в этот канал.", flush=True)
            return

        me = await self._bot_member(guild)
        missing, bad = [], []
        for rid in role_ids:
            role = guild.get_role(rid)
            if role is None:
                missing.append(str(rid))
            elif not self._can_give(me, role):
                bad.append(f"{role.name} ({rid})")
        if missing:
            print(f"⚠ На сервере нет ролей с ID: {', '.join(missing)}. Рулетка не открыта.", flush=True)
            return
        if bad:
            top = max((r.position for r in me.roles), default=0)
            print("⚠ Бот не может выдать роли (они не ниже самой высокой роли бота, позиция "
                  f"{top}, либо системные): " + ", ".join(bad) + ". Рулетка не открыта.", flush=True)
            return
        if not me.guild_permissions.manage_roles:
            print("⚠ У бота нет права «Управление ролями». Рулетка не открыта.", flush=True)
            return

        texts = get_texts(preset)
        sid = self.db.create(gid, cid, role_ids, preset)
        try:
            msg = await channel.send(
                texts["intro"],
                view=RouletteView(self, sid, texts["button_label"], texts["button_emoji"]),
                allowed_mentions=NO_PINGS)
        except discord.HTTPException as e:
            self.db.delete(sid)
            print(f"⚠ Не удалось отправить сообщение (HTTP {e.status}): {e.text}", flush=True)
            return
        self.db.set_message(sid, msg.id)
        names = ", ".join(guild.get_role(r).name for r in role_ids)
        print(f"✔ Рулетка #{sid} открыта: «{guild.name}» -> #{getattr(channel, 'name', cid)}. "
              f"Ролей: {len(role_ids)} ({names}). Набор текстов: {preset}.", flush=True)

    def restore_views(self):
        """После перезапуска заново подключает кнопки."""
        for g in self.db.active():
            t = get_texts(g["preset"])
            self.bot.add_view(RouletteView(self, g["session_id"], t["button_label"], t["button_emoji"]),
                              message_id=g["message_id"])

    async def purge_loop(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                removed = self.db.purge(PURGE_DAYS)
                if removed:
                    log.info("Рулетка ролей: удалено старых рулеток: %d", removed)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Сбой уборки старых рулеток")
            await asyncio.sleep(86400)

    # ==================== Роли ====================

    @staticmethod
    def _pool(guild, role_ids: list) -> list:
        """Роли рулетки, которые реально есть на сервере (удалённые отбрасываются)."""
        if guild is None:
            return []
        roles = [guild.get_role(rid) for rid in role_ids]
        return [r for r in roles if r is not None]

    async def _bot_member(self, guild):
        """Свежий участник-бот прямо из Discord (кэш без интента members может не знать всех его ролей)."""
        try:
            return await guild.fetch_member(self.bot.user.id)
        except discord.HTTPException:
            return guild.me

    @staticmethod
    def _can_give(me, role) -> bool:
        """Может ли бот выдать роль: по реальным ролям бота, а не по кэшу."""
        if role.is_default() or role.managed:
            return False
        if me is None:
            return False
        if me.id == me.guild.owner_id:
            return True
        top = max((r.position for r in me.roles), default=0)
        return role.position < top

    async def _taken_roles(self, guild) -> set:
        """ID ролей из ONE_USER_LIMIT, которые уже есть хотя бы у одного участника."""
        limited = set()
        for item in ONE_USER_LIMIT:
            try:
                limited.add(int(item))
            except (TypeError, ValueError):
                continue
        roles = [r for r in guild.roles if r.id in limited]
        if not roles:
            return set()
        if not guild.chunked:
            try:
                await guild.chunk()
            except Exception as e:
                if guild.id not in self._warned_members:
                    self._warned_members.add(guild.id)
                    log.warning("[%s] ONE_USER_LIMIT: список участников не загружен (%s). "
                                "Включите Server Members Intent: проверка может быть неточной.",
                                guild.name, e)
        return {r.id for r in roles if r.members}

    @staticmethod
    async def _say(interaction: discord.Interaction, text: str):
        """Скрытый ответ: работает и до, и после defer()."""
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    # ==================== Нажатие «Играть» ====================

    async def play(self, interaction: discord.Interaction, session_id: int):
        await interaction.response.defer(ephemeral=True)       # add_roles и fetch_member могут занять время
        g = self.db.get(session_id)
        guild = interaction.guild
        if g is None or guild is None:
            await self._say(interaction, "Эта рулетка уже закрыта.")
            return
        texts = get_texts(g["preset"])

        async with self.locks[session_id]:
            roles = self._pool(guild, _roles_of(g))
            if not roles:
                await self._say(interaction, "Список ролей не настроен. Сообщите администрации.")
                return

            # Свежий список ролей человека: так двойной клик не выдаст вторую роль
            try:
                member = await guild.fetch_member(interaction.user.id)
            except discord.HTTPException:
                member = interaction.user
            have = {r.id for r in member.roles}
            if any(r.id in have for r in roles):
                await self._say(interaction, texts["already"])
                return

            me = await self._bot_member(guild)
            free = [r for r in roles if self._can_give(me, r)]
            if not free:
                await self._say(interaction, "Бот не может выдать эти роли. Сообщите администрации.")
                return

            taken = await self._taken_roles(guild)
            if taken:
                free = [r for r in free if r.id not in taken]
                if not free:
                    await self._say(interaction, texts["all_taken"])
                    return

            role = random.choice(free)
            try:
                await member.add_roles(role, reason="Рулетка ролей")
            except discord.Forbidden:
                await self._say(interaction, "Боту не хватает прав, чтобы выдать роль. Сообщите администрации.")
                return

            self.db.save_result(session_id, member.id, member.display_name, role.id, role.name)
            await self._say(interaction, texts["got_role"].replace("{role}", esc(role.name)))
            await self._refresh_list(g, texts)

    # ==================== Список выданных ролей ====================

    def _list_text(self, session_id: int, texts: dict) -> str:
        rows = self.db.results(session_id)
        head = texts["list_head"]
        lines = [f"{esc(r['name'])} — {esc(r['role_name'])}" for r in rows]

        budget = LIST_LIMIT - len(head) - 40                  # запас под строку «… и ещё N»
        shown, size = [], 0
        for line in reversed(lines):                          # при нехватке места остаются самые новые
            if size + len(line) + 1 > budget:
                break
            shown.append(line)
            size += len(line) + 1
        shown.reverse()
        hidden = len(lines) - len(shown)

        out = [head]
        if hidden:
            out.append(f"… и ещё {hidden}")
        out += shown
        return "\n".join(out)

    async def _refresh_list(self, g, texts: dict):
        """Первое нажатие: новое сообщение под рулеткой (ответом на неё). Дальше: правка этого сообщения."""
        sid = g["session_id"]
        text = self._list_text(sid, texts)
        chan = self.bot.get_partial_messageable(g["channel_id"])
        try:
            if g["list_message_id"]:
                try:
                    await chan.get_partial_message(g["list_message_id"]).edit(
                        content=text, allowed_mentions=NO_PINGS)
                    return
                except discord.NotFound:                      # список удалили: отправим заново
                    pass
            try:
                msg = await chan.send(text, reference=chan.get_partial_message(g["message_id"]),
                                      allowed_mentions=NO_PINGS)
            except discord.HTTPException:                     # сообщение с кнопкой удалили: без ответа
                msg = await chan.send(text, allowed_mentions=NO_PINGS)
            self.db.set_list_message(sid, msg.id)
        except discord.HTTPException:
            log.exception("Не удалось обновить список рулетки ролей #%s", sid)

# ==================== Консольная команда ====================

def console_roulette(ctrl: RouletteController):
    async def handler(bot, args: list):
        if not args:
            print(USAGE, flush=True)
            return
        await ctrl.console_launch(args)
    return handler

# ==================== Точка входа ====================

def setup(bot):
    """Точка входа игры: вызывается из main.py."""
    ctrl = RouletteController(bot, Storage(bot.clock))
    ctrl.restore_views()
    ctrl.purge_task = asyncio.create_task(ctrl.purge_loop())
    bot.console_commands["-roulette"] = console_roulette(ctrl)