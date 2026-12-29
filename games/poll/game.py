"""Контроллер опроса: запуск из консоли, публичное сообщение, скрытое окно голосования, таймер окончания,
закрытие с итоговой картинкой и восстановление после перезапуска."""
import asyncio
import io
import logging
from typing import Optional

import discord

from config import DEV_ID, TZ
from core.avatars import load_avatars
from core.bump import should_bump
from core.errors import TECH_ERROR_TEXT, report_error
from core.locks import LockMap
from .console import console_poll, console_pollscript
from .logic import page_slice, parse_new_end, selectable, summary, voted_ranking
from .render import WinnerToken, render_result_async
from .rules import POLL_IMAGE_MAX_WINNERS, POLL_REFRESH_SECONDS, POLL_TIMER_CHUNK_SECONDS
from .storage import Storage
from .texts import (
    CLOSED_TEXT, NOBODY_TEXT, VOTED_TEXT, board_text, header_emoji,
    ranking_texts, result_texts, stats_line, vote_answer,
)
from .views import PollView, VoteView
from .models import decode_background

log = logging.getLogger("stacy.poll")
NO_PINGS = discord.AllowedMentions.none()

class PollController:
    def __init__(self, bot, storage: Storage):
        self.bot = bot
        self.db = storage
        self.locks = LockMap()           # смена состояния опроса: голос, страница, закрытие (быстро, без запросов к Discord)
        self.pub_locks = LockMap()       # правка публичного сообщения: по одной за раз
        self.refresh_tasks: dict = {}    # poll_id -> отложенное обновление табло
        self.timers: dict = {}           # poll_id -> таймер окончания

    # ==================== Запуск и восстановление ====================

    async def launch(self, channel, script, ends, candidates: list) -> int:
        """Создаёт опрос, публикует сообщение и ставит таймер. Вызывается из консоли после подтверждения."""
        poll_id = self.db.create_poll(channel.guild.id, channel.id, script, ends, candidates)
        content, view = self._board(self.db.get(poll_id))
        try:
            msg = await channel.send(content, view=view, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            self.db.abort(poll_id, "error")
            raise
        self.db.set_message(poll_id, msg.id)
        self._schedule_expiry(poll_id)
        return poll_id

    def restore_views(self):
        """После перезапуска: кнопки идущих опросов подключаются заново, таймеры ставятся снова.
        Опрос, срок которого вышел, пока бот был выключен, закрывается сразу после готовности бота."""
        for g in self.db.active():
            pid = g["poll_id"]
            _items, page, pages = page_slice(self.db.candidates(pid), g["page"])
            self.bot.add_view(PollView(self, pid, page, pages), message_id=g["message_id"])
            self._schedule_expiry(pid)

    # ==================== Таймер окончания ====================

    def _schedule_expiry(self, poll_id: int):
        self._cancel_timer(poll_id)
        self.timers[poll_id] = asyncio.create_task(self._expire(poll_id))

    def _cancel_timer(self, poll_id: int):
        task = self.timers.pop(poll_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _drop_tasks(self, poll_id: int):
        """Останавливает таймер окончания и отложенное обновление табло этого опроса."""
        self._cancel_timer(poll_id)
        task = self.refresh_tasks.pop(poll_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _expire(self, poll_id: int):
        """Ждёт срока окончания и закрывает опрос. Сон идёт отрезками: после каждого срок сверяется с часами бота
        (их поправляет сверка с Discord), поэтому дрейф часов за много дней не накапливается."""
        try:
            await self.bot.wait_until_ready()
            while True:
                g = self.db.get(poll_id)
                if g is None or g["status"] != "open":
                    return
                left = (Storage.ends_of(g) - self.bot.clock.now()).total_seconds()
                if left <= 0:
                    break
                await asyncio.sleep(min(left, POLL_TIMER_CHUNK_SECONDS))
            await self.close_poll(poll_id, "done")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Сбой таймера опроса #%s", poll_id)
            await self._fail_silent(poll_id)
        finally:
            if self.timers.get(poll_id) is asyncio.current_task():
                self.timers.pop(poll_id, None)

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
            # сохранённая страница могла выйти за границы (например, изменился размер страницы)
            _items, page, pages = page_slice(self.db.candidates(poll_id), g["page"])
            self.db.set_page(poll_id, max(0, min(pages - 1, page + step)))
        await self._publish(poll_id)

    async def open_vote(self, interaction: discord.Interaction, poll_id: int):
        """Кнопка «Голосовать»: скрытое окно выбора кандидата."""
        g = self.db.get(poll_id)
        if g is None or g["status"] != "open" or Storage.ends_of(g) <= self.bot.clock.now():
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
        view = VoteView(self, poll_id, g["title"], header_emoji(g), options)
        await interaction.response.send_message(view.text, view=view, ephemeral=True)
        view.origin = interaction

    async def cast_vote(self, interaction: discord.Interaction, poll_id: int, target):
        """«Подтвердить» в скрытом окне: запись голоса (одна транзакция в Storage.vote) и ответ игроку."""
        user = interaction.user
        async with self.locks[poll_id]:
            verdict = self.db.vote(poll_id, user.id, user.display_name, target.uid)
        if verdict == "ok":
            self._request_refresh(poll_id)                              # до ответа: устаревшее нажатие не оставит табло без правки
        await interaction.response.edit_message(content=vote_answer(verdict, target.name), view=None)

    async def remove_vote(self, poll_id: int, voter_id: int) -> str:
        """Снятие голоса из консоли. Возвращает вердикт Storage.unvote(); при 'ok' обновляет табло."""
        async with self.locks[poll_id]:
            verdict = self.db.unvote(poll_id, voter_id)
        if verdict == "ok":
            await self._publish(poll_id)
        return verdict

    async def change_end(self, poll_id: int, text: str) -> tuple:
        """Смена срока из консоли -> (новый срок, None) или (None, текст ошибки).
        Срок проверяется заново: пока ждали подтверждения, время ушло вперёд."""
        async with self.locks[poll_id]:
            g = self.db.get(poll_id)
            if g is None or g["status"] != "open":
                return None, "Опрос уже закрыт: изменить срок нельзя."
            end, err = parse_new_end(text, Storage.ends_of(g), self.bot.clock.now(), TZ)
            if err:
                return None, err
            if not self.db.set_ends(poll_id, end):
                return None, "Опрос уже закрыт: изменить срок нельзя."
            self._schedule_expiry(poll_id)          # старый таймер отменяется, новый берёт срок из БД
        await self._publish(poll_id)                # на табло сразу появляется новая дата
        return end, None

    # ==================== Закрытие и итоги ====================

    async def close_poll(self, poll_id: int, result: str = "done") -> bool:
        """Закрывает идущий опрос: кнопки убираются, итоги отправляются отдельным сообщением (с картинкой).
        True - закрыт сейчас; False - уже был закрыт (таймер, -poll stop и догон не закроют его дважды)."""
        async with self.locks[poll_id]:
            if not self.db.finish(poll_id, result):
                return False
        self._drop_tasks(poll_id)
        await self._publish(poll_id)
        await self._send_results(poll_id)
        return True

    async def _result_image(self, g, names: dict, counts: dict) -> Optional[bytes]:
        """PNG-итог или None: победителя нет либо не удалось нарисовать (тогда итоги уйдут одним текстом)."""
        s = summary(counts)
        if not s["winners"]:
            return None
        try:
            cands = {c.uid: c for c in self.db.candidates(g["poll_id"])}
            ordered = sorted(s["winners"], key=lambda u: (names.get(u, "").casefold(), u))
            shown = ordered[:POLL_IMAGE_MAX_WINNERS]
            extra = len(ordered) - len(shown)
            avatars = await load_avatars({u: cands[u].avatar_url for u in shown if u in cands})
            tokens = [WinnerToken(u, names.get(u, ""), avatars.get(u)) for u in shown]
            return await render_result_async(g["title"], tokens, stats_line(s, len(ordered) > 1), extra,
                                             decode_background(g["background"]))
        except Exception:
            log.exception("Не удалось нарисовать итог опроса #%s", g["poll_id"])
            return None

    async def _send_part(self, chan, text: str, png: Optional[bytes], poll_id: int) -> bool:
        """Одно сообщение итогов (с картинкой, если она есть). Не вышло с картинкой - повтор без неё."""
        for with_file in ((True, False) if png else (False,)):
            kw = {"file": discord.File(io.BytesIO(png), filename=f"poll_{poll_id}.png")} if with_file else {}
            try:
                await chan.send(text, allowed_mentions=NO_PINGS, **kw)
                return True
            except discord.HTTPException:
                log.exception("Не удалось отправить итоги опроса #%s (с картинкой: %s)", poll_id, with_file)
        return False

    async def _send_results(self, poll_id: int):
        g = self.db.get(poll_id)
        if g is None:
            return
        names = {c.uid: c.name for c in self.db.candidates(poll_id)}
        counts = self.db.counts(poll_id)
        ballots = [] if g["anonymous"] else self.db.ballots(poll_id)
        parts = result_texts(poll_id, g["title"], bool(g["anonymous"]), names, counts, ballots)
        png = await self._result_image(g, names, counts)
        chan = self.bot.get_partial_messageable(g["channel_id"])
        for i, text in enumerate(parts):
            if not await self._send_part(chan, text, png if i == 0 else None, poll_id):
                return

    async def post_ranking(self, poll_id: int) -> bool:
        """Публикует в канале опроса полный список получивших голоса. Только для завершённого опроса."""
        g = self.db.get(poll_id)
        if g is None or g["status"] != "closed":
            return False
        ranking = voted_ranking(self.db.candidates(poll_id), self.db.counts(poll_id))
        if not ranking:
            return False
        chan = self.bot.get_partial_messageable(g["channel_id"])
        for text in ranking_texts(g["title"], ranking):
            if not await self._send_part(chan, text, None, poll_id):
                return False
        return True

    # ==================== Ошибки и уборка ====================

    async def fail(self, interaction: discord.Interaction, poll_id: int, error: BaseException):
        """Нештатный сбой в публичной кнопке: опрос закрывается, в консоли Traceback, игроку скрытое извинение."""
        self._drop_tasks(poll_id)
        self.db.abort(poll_id, "error")
        await report_error(interaction, error, ephemeral=True)
        await self._publish(poll_id)

    async def _fail_silent(self, poll_id: int):
        """То же для сбоя без взаимодействия (таймер): табло показывает ошибку, в канал уходит извинение."""
        try:
            self._drop_tasks(poll_id)
            self.db.abort(poll_id, "error")                              # False, если опрос уже закрыт: тогда просто обновим табло
            await self._publish(poll_id)
            g = self.db.get(poll_id)
            if g is not None:
                await self.bot.get_partial_messageable(g["channel_id"]).send(TECH_ERROR_TEXT.format(dev=DEV_ID))
        except Exception:
            log.exception("Не удалось сообщить о сбое опроса #%s", poll_id)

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
    ctrl.restore_views()
    ctrl.purge_task = asyncio.create_task(ctrl.purge_loop())
    bot.console_commands["-poll"] = console_poll(ctrl)
    bot.console_commands["-pollscript"] = console_pollscript(ctrl)