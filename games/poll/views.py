"""Кнопки опроса. Публичные постоянные: timeout=None и custom_id вида poll:ID_опроса:действие.
Скрытое окно голосования не постоянное: живёт POLL_CONFIRM_SECONDS секунд без действий."""
from contextlib import suppress

import discord

from core.errors import is_expired, report_error
from .logic import has_next, has_prev, page_slice
from .rules import POLL_CONFIRM_SECONDS
from .texts import CANCEL_TEXT, TIMEOUT_TEXT, confirm_text, pick_text

SECONDARY, SUCCESS = discord.ButtonStyle.secondary, discord.ButtonStyle.success

class PollView(discord.ui.View):
    """Под публичным сообщением: листание списка кандидатов (общее для всех) и «Голосовать».
    Кнопки листания показываются, только когда есть куда листать. Собирается из состояния опроса (БД)."""

    def __init__(self, ctrl, poll_id: int, page: int, pages: int):
        super().__init__(timeout=None)
        self.ctrl, self.poll_id = ctrl, poll_id

        def button(label, style, action, callback, emoji):
            b = discord.ui.Button(label=label, style=style, emoji=emoji,
                                  custom_id=f"poll:{poll_id}:{action}", row=0)
            b.callback = callback
            self.add_item(b)

        if has_prev(page):
            button("Назад", SECONDARY, "prev", self._on_prev, "⬅️")
        button("Голосовать", SUCCESS, "vote", self._on_vote, "🗳")
        if has_next(page, pages):
            button("Далее", SECONDARY, "next", self._on_next, "➡️")

    async def _on_prev(self, i: discord.Interaction):
        await self.ctrl.turn_page(i, self.poll_id, -1)

    async def _on_next(self, i: discord.Interaction):
        await self.ctrl.turn_page(i, self.poll_id, 1)

    async def _on_vote(self, i: discord.Interaction):
        await self.ctrl.open_vote(i, self.poll_id)

    async def on_error(self, interaction, error, item):
        if is_expired(error):
            return
        await self.ctrl.fail(interaction, self.poll_id, error)
        self.stop()

class VoteView(discord.ui.View):
    """Скрытое окно голосования: выпадающий список (по POLL_PAGE_SIZE человек, со своим листанием),
    затем подтверждение «Вы голосуете за X». Голос записывается только по кнопке «Подтвердить»."""

    def __init__(self, ctrl, poll_id: int, title: str, emoji: str, options: list):
        super().__init__(timeout=POLL_CONFIRM_SECONDS)
        self.ctrl, self.poll_id, self.title, self.emoji = ctrl, poll_id, title, emoji
        self.options = options                     # кандидаты, которых этот человек вправе выбрать
        self.page = 0
        self.target = None                         # выбранный кандидат (экран подтверждения)
        self.origin = None                         # нажатие, открывшее окно (для правки по тайм-ауту)
        self.rebuild()

    @property
    def text(self) -> str:
        if self.target is not None:
            return confirm_text(self.title, self.emoji, self.target.name)
        _items, page, pages = page_slice(self.options, self.page)
        return pick_text(self.title, self.emoji, page, pages)

    def _button(self, label: str, style, callback, row=None):
        b = discord.ui.Button(label=label, style=style, row=row)
        b.callback = callback
        self.add_item(b)

    def rebuild(self):
        """Пересобирает кнопки под текущий экран (выбор или подтверждение)."""
        self.clear_items()
        if self.target is not None:
            self._button("✅ Подтвердить", SUCCESS, self._on_confirm)
            self._button("◀ Назад", SECONDARY, self._on_back)
            return
        items, self.page, pages = page_slice(self.options, self.page)
        options = []
        for c in items:
            desc = f"@{c.username}"[:100] if c.username and c.username.casefold() != c.name.casefold() else None
            options.append(discord.SelectOption(label=c.name[:100] or "?", value=str(c.uid), description=desc))
        select = discord.ui.Select(placeholder="Выберите, за кого голосуете", options=options, row=0)
        select.callback = self._make_select(select)
        self.add_item(select)
        if has_prev(self.page):
            self._button("⬅ Пред.", SECONDARY, self._on_prev, row=1)
        if has_next(self.page, pages):
            self._button("След. ➡", SECONDARY, self._on_next, row=1)
        self._button("Отмена", SECONDARY, self._on_cancel, row=1)

    def _make_select(self, select: discord.ui.Select):
        async def callback(interaction: discord.Interaction):
            uid = int(select.values[0])
            target = next((c for c in self.options if c.uid == uid), None)
            if target is None:
                await interaction.response.send_message("Такого кандидата нет в списке.", ephemeral=True)
                return
            self.target = target
            self.rebuild()
            await interaction.response.edit_message(content=self.text, view=self)
        return callback

    async def _on_prev(self, interaction: discord.Interaction):
        self.page -= 1
        self.rebuild()
        await interaction.response.edit_message(content=self.text, view=self)

    async def _on_next(self, interaction: discord.Interaction):
        self.page += 1
        self.rebuild()
        await interaction.response.edit_message(content=self.text, view=self)

    async def _on_back(self, interaction: discord.Interaction):
        self.target = None
        self.rebuild()
        await interaction.response.edit_message(content=self.text, view=self)

    async def _on_cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content=CANCEL_TEXT, view=None)

    async def _on_confirm(self, interaction: discord.Interaction):
        self.stop()
        await self.ctrl.cast_vote(interaction, self.poll_id, self.target)

    async def on_timeout(self):
        if self.origin is not None:
            with suppress(discord.HTTPException):
                await self.origin.edit_original_response(content=TIMEOUT_TEXT, view=None)

    async def on_error(self, interaction, error, item):
        if is_expired(error):
            return
        self.stop()
        await report_error(interaction, error, ephemeral=True)