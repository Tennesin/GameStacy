"""Кнопка рулетки ролей. Постоянная: timeout=None и фиксированный custom_id вида rr:ID:play."""
import discord

from core.errors import is_expired, report_error

class RouletteView(discord.ui.View):
    def __init__(self, ctrl, session_id: int, label: str = "Играть", emoji: str = "🎰"):
        super().__init__(timeout=None)
        self.ctrl, self.session_id = ctrl, session_id
        btn = discord.ui.Button(label=label, emoji=emoji or None, style=discord.ButtonStyle.success,
                                custom_id=f"rr:{session_id}:play")
        btn.callback = self._on_play
        self.add_item(btn)

    async def _on_play(self, interaction: discord.Interaction):
        await self.ctrl.play(interaction, self.session_id)

    async def on_error(self, interaction, error, item):
        if is_expired(error):
            return
        await report_error(interaction, error, ephemeral=True)