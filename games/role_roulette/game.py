"""Контроллер рулетки ролей: запуск, выдача случайной роли, список выданных ролей, восстановление кнопок."""
import asyncio
import logging
import random

import discord
from discord import app_commands

from config import ROLES
from core.full_games import FullGame
from core.locks import LockMap
from core.players import esc
from .storage import Storage
from .views import RouletteView

log = logging.getLogger("stacy.roles")

NO_PINGS = discord.AllowedMentions.none()
LIST_LIMIT = 1990                  # лимит Discord 2000 символов на сообщение
PURGE_DAYS = 30

INTRO = ("🎰 **Рулетка ролей**\n"
         "Нажмите «Играть»: бот выдаст вам случайную роль из списка. "
         "Одному человеку достаётся одна роль.")

class RouletteController:
    def __init__(self, bot, storage: Storage):
        self.bot = bot
        self.db = storage
        self.locks = LockMap()

    # ==================== Запуск ====================

    async def new_roulette(self, interaction: discord.Interaction):
        """Слеш-команда /roleroulette."""
        if not self._pool(interaction.guild):
            await interaction.response.send_message(
                "Для этого сервера не задан список ролей (параметр ROLES в config.py).", ephemeral=True)
            return
        sid = self.db.create(interaction.guild_id, interaction.channel_id)
        try:
            await interaction.response.send_message(INTRO, view=RouletteView(self, sid),
                                                    allowed_mentions=NO_PINGS)
            msg = await interaction.original_response()
        except discord.HTTPException:
            self.db.delete(sid)
            raise
        self.db.set_message(sid, msg.id)

    async def launch(self, channel, home_id=None) -> int:
        """Запуск из консоли (-game run roles ID_канала). home_id не используется: рулетка работает в любом канале."""
        if not self._pool(channel.guild):
            print("⚠ Для этого сервера не задан список ролей (ROLES в config.py): "
                  "рулетка откроется, но роли выдаваться не будут.", flush=True)
        sid = self.db.create(channel.guild.id, channel.id)
        try:
            msg = await channel.send(INTRO, view=RouletteView(self, sid), allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            self.db.delete(sid)
            raise
        self.db.set_message(sid, msg.id)
        return sid

    def restore_views(self):
        """После перезапуска заново подключает кнопки."""
        for g in self.db.active():
            self.bot.add_view(RouletteView(self, g["session_id"]), message_id=g["message_id"])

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
    def _pool(guild) -> list:
        """Роли из ROLES, которые реально есть на сервере (опечатки в ID отбрасываются)."""
        if guild is None:
            return []
        roles = [guild.get_role(rid) for rid in ROLES.get(guild.id, ())]
        return [r for r in roles if r is not None]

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

        async with self.locks[session_id]:
            roles = self._pool(guild)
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
                await self._say(interaction, "У вас уже есть роль.")
                return

            free = [r for r in roles if r.is_assignable()]    # бот может выдать: роль ниже его роли, не системная
            if not free:
                await self._say(interaction, "Бот не может выдать эти роли. Сообщите администрации.")
                return

            role = random.choice(free)
            try:
                await member.add_roles(role, reason="Рулетка ролей")
            except discord.Forbidden:
                await self._say(interaction, "Боту не хватает прав, чтобы выдать роль. Сообщите администрации.")
                return

            self.db.save_result(session_id, member.id, member.display_name, role.id, role.name)
            await self._say(interaction, f"🎰 Вам выпала роль: **{esc(role.name)}**")
            await self._refresh_list(g)

    # ==================== Список выданных ролей ====================

    def _list_text(self, session_id: int) -> str:
        rows = self.db.results(session_id)
        head = "🎰 **Рулетка ролей** · кто какую роль получил:"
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

    async def _refresh_list(self, g):
        """Первое нажатие: новое сообщение под рулеткой (ответом на неё). Дальше: правка этого сообщения."""
        sid = g["session_id"]
        text = self._list_text(sid)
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

# ==================== Точка входа ====================

def setup(bot):
    """Точка входа игры: вызывается из main.py."""
    ctrl = RouletteController(bot, Storage(bot.clock))
    ctrl.restore_views()
    ctrl.purge_task = asyncio.create_task(ctrl.purge_loop())
    bot.full_games["roles"] = FullGame("roles", "Рулетка ролей", ctrl.launch)

    @app_commands.command(name="roleroulette", description="Рулетка ролей: открыть кнопку «Играть»")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    async def roleroulette(interaction: discord.Interaction):
        await ctrl.new_roulette(interaction)

    bot.tree.add_command(roleroulette)