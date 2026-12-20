"""Контроллер опроса: запуск из консоли, публичное сообщение, скрытое окно голосования, закрытие.
Этап 6 добавит сюда таймер окончания и восстановление после перезапуска, этап 7 - картинку."""
import asyncio
import logging

import discord

from core.bump import should_bump
from core.errors import report_error
from core.locks import LockMap
from .console import console_poll, console_pollscript
from .logic import page_slice, selectable
from .rules import POLL_REFRESH_SECONDS
from .storage import Storage
from .texts import (
    CLOSED_TEXT, NOBODY_TEXT, VOTED_TEXT, board_text, result_texts, vote_answer,
)
from .views import PollView, VoteView

log = logging.getLogger("stacy.poll")
NO_PINGS = discord.AllowedMentions.none()

class PollController:
    def __init__(self, bot, storage: Storage):
        self.bot = bot
        self.db = storage
        self.locks = LockMap()           # смена состояния опроса: голос, страница, закрытие (быстро, без запросов к Discord)
        self.pub_locks = LockMap()       # правка публичного сообщения: по одной за раз
        self.refresh_tasks: dict = {}    # poll_id -> отложенное обновление табло

    # ==================== Запуск ====================

    async def launch(self, channel, script, ends, candidates: list) -> int:
        """Создаёт опрос и публикует сообщение. Вызывается из консоли после подтверждения."""
        poll_id = self.db.create_poll(channel.guild.id, channel.id, script, ends, candidates)
        content, view = self._board(self.db.get(poll_id))
        try:
            msg = await channel.send(content, view=view, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            self.db.abort(poll_id, "error")
            raise
        self.db.set_message(poll_id, msg.id)
        return poll_id

    # ==================== Публичное сообщение ====================

    def _board(self, g) -> tuple:
        """(текст, кнопки) по строке БД. У закрытого опроса кнопок нет."""
        pid = g["poll_id"]
        items, page, pages = page_slice(self.db.candidates(pid), g["page"])
        ends_ts = int(Storage.ends_of(g).timestamp())
        text = board_text(g, items, page, pages, self.db.voted_count(pid), ends_ts)
        view = PollView(self, pid, page, pages) if g["status"] == "open" else None
        return text, view

    async def _publish(self, poll_id: int):
        """Единая точка обновления публичного сообщения: правка или, если под ним накопилась болтовня,
        отправка заново внизу канала (should_bump). Содержимое всегда берётся из БД."""
        async with self.pub_locks[poll_id]:
            g = self.db.get(poll_id)
            if g is None or not g["message_id"]:
                return
            content, view = self._board(g)
            chan = self.bot.get_partial_messageable(g["channel_id"])
            if g["status"] == "open" and await should_bump(self.bot, g["channel_id"], g["message_id"]):
                try:
                    new = await chan.send(content, view=view, allowed_mentions=NO_PINGS)
                except discord.HTTPException:
                    log.exception("Не удалось поднять табло опроса #%s, правлю старое", poll_id)
                else:
                    old = g["message_id"]
                    self.db.set_message(poll_id, new.id)
                    try:
                        await chan.get_partial_message(old).delete()
                    except discord.HTTPException:
                        pass
                    return
            try:
                await chan.get_partial_message(g["message_id"]).edit(
                    content=content, view=view, allowed_mentions=NO_PINGS)
            except discord.NotFound:                                   # сообщение удалили: присылаем новое
                try:
                    new = await chan.send(content, view=view, allowed_mentions=NO_PINGS)
                    self.db.set_message(poll_id, new.id)
                except discord.HTTPException:
                    log.exception("Не удалось отправить табло опроса #%s", poll_id)
            except discord.HTTPException:
                log.exception("Не удалось обновить табло опроса #%s", poll_id)

    def _request_refresh(self, poll_id: int):
        """После голоса табло обновляется не сразу, а через POLL_REFRESH_SECONDS: пачка голосов даёт одну правку."""
        if poll_id not in self.refresh_tasks:
            self.refresh_tasks[poll_id] = asyncio.create_task(self._refresh_later(poll_id))

    async def _refresh_later(self, poll_id: int):
        try:
            await asyncio.sleep(POLL_REFRESH_SECONDS)
            self.refresh_tasks.pop(poll_id, None)                       # голоса после этого момента запланируют новую правку
            await self._publish(poll_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Сбой обновления табло опроса #%s", poll_id)
        finally:
            if self.refresh_tasks.get(poll_id) is asyncio.current_task():
                self.refresh_tasks.pop(poll_id, None)

    # ==================== Действия игроков ====================

    async def turn_page(self, interaction: discord.Interaction, poll_id: int, step: int):
        """Листание списка кандидатов на публичном сообщении (общее для всех)."""
        await interaction.response.defer()
        async with self.locks[poll_id]:
            g = self.db.get(poll_id)
            if g is None or g["status"] != "open":
                await interaction.followup.send(CLOSED_TEXT, ephemeral=True)
                return
            pages = page_slice(self.db.candidates(poll_id), 0)[2]
            self.db.set_page(poll_id, max(0, min(pages - 1, g["page"] + step)))
        await self._publish(poll_id)

    async def open_vote(self, interaction: discord.Interaction, poll_id: int):
        """Кнопка «Голосовать»: скрытое окно выбора кандидата."""
        g = self.db.get(poll_id)
        if g is None or g["status"] != "open":
            await interaction.response.send_message(CLOSED_TEXT, ephemeral=True)
            return
        uid = interaction.user.id
        if self.db.has_voted(poll_id, uid):
            await interaction.response.send_message(VOTED_TEXT, ephemeral=True)
            return
        options = selectable(self.db.candidates(poll_id), uid)
        if not options:
            await interaction.response.send_message(NOBODY_TEXT, ephemeral=True)
            return
        view = VoteView(self, poll_id, g["title"], options)
        await interaction.response.send_message(view.text, view=view, ephemeral=True)
        view.origin = interaction

    async def cast_vote(self, interaction: discord.Interaction, poll_id: int, target):
        """«Подтвердить» в скрытом окне: запись голоса (одна транзакция в Storage.vote) и ответ игроку."""
        user = interaction.user
        async with self.locks[poll_id]:
            verdict = self.db.vote(poll_id, user.id, user.display_name, target.uid)
            await interaction.response.edit_message(content=vote_answer(verdict, target.name), view=None)
        if verdict == "ok":
            self._request_refresh(poll_id)

    # ==================== Закрытие ====================

    async def close_poll(self, poll_id: int, result: str = "done") -> bool:
        """Закрывает идущий опрос: кнопки убираются, итоги отправляются отдельным сообщением.
        True - закрыт сейчас; False - уже был закрыт (таймер и -poll stop не закроют его дважды)."""
        async with self.locks[poll_id]:
            if not self.db.finish(poll_id, result):
                return False
        task = self.refresh_tasks.pop(poll_id, None)
        if task is not None:
            task.cancel()
        await self._publish(poll_id)
        await self._send_results(poll_id)
        return True

    async def _send_results(self, poll_id: int):
        g = self.db.get(poll_id)
        if g is None:
            return
        names = {c.uid: c.name for c in self.db.candidates(poll_id)}
        ballots = [] if g["anonymous"] else self.db.ballots(poll_id)
        parts = result_texts(poll_id, g["title"], bool(g["anonymous"]), names, self.db.counts(poll_id), ballots)
        chan = self.bot.get_partial_messageable(g["channel_id"])
        for text in parts:
            try:
                await chan.send(text, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                log.exception("Не удалось отправить итоги опроса #%s", poll_id)
                return

    async def fail(self, interaction: discord.Interaction, poll_id: int, error: BaseException):
        """Нештатный сбой в кнопке: опрос закрывается, в консоли Traceback, игроку скрытое извинение."""
        task = self.refresh_tasks.pop(poll_id, None)
        if task is not None:
            task.cancel()
        self.db.abort(poll_id, "error")
        await report_error(interaction, error, ephemeral=True)
        await self._publish(poll_id)

    async def purge_loop(self):
        """Раз в сутки удаляет закрытые опросы старше 30 дней."""
        await self.bot.wait_until_ready()
        while True:
            try:
                removed = self.db.purge(30)
                if removed:
                    log.info("Опрос: удалено старых опросов: %d", removed)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Сбой уборки старых опросов")
            await asyncio.sleep(86400)

# ==================== Точка входа ====================

def setup(bot):
    """Точка входа игры: вызывается из main.py. Слеш-команд нет, только консоль."""
    ctrl = PollController(bot, Storage(bot.clock))
    ctrl.purge_task = asyncio.create_task(ctrl.purge_loop())
    bot.console_commands["-poll"] = console_poll(ctrl)
    bot.console_commands["-pollscript"] = console_pollscript(ctrl)