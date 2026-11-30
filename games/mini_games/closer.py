"""Мини-игра «Будь ближе!»: числа 1-12 замкнуты в кольцо (после 12 снова идёт 1)."""
import random

from .base import MiniGame

class CloserGame(MiniGame):
    key = "closer"
    title = "Будь ближе!"
    pick_min, pick_max = 1, 12
    GOAL = 5
    pick_row_width = 4
    rules = (f"Выберите кнопкой любое число от **{pick_min} до {pick_max}**.\n"
             f"Числа стоят по кругу: после {pick_max} снова идёт {pick_min}, "
             f"так что {pick_max} и {pick_min} — соседи.\n"
             f"Стейси бросает кубик ({pick_min}-{pick_max}). Тот, чьё число совпало или оказалось ближе всех "
             "к выпавшему (считая по кругу), получает 1 балл; если таких несколько, балл получают все. "
             f"Побеждает тот, кто первым наберёт {GOAL} баллов.")

    def ring_dist(self, a: int, b: int) -> int:
        """Расстояние между числами по кольцу: 12 и 1 — соседи (расстояние 1)."""
        size = self.pick_max - self.pick_min + 1
        d = abs(a - b)
        return min(d, size - d)

    def fill_bots(self, ids=None):
        """Боты выбирают числа так, чтобы равномерно делить кольцо."""
        options = list(range(self.pick_min, self.pick_max + 1))
        for b in sorted(self.bots if ids is None else ids):
            if b not in self.bots or b in self.picks:
                continue
            taken = list(self.picks.values())
            free = [o for o in options if o not in taken] or options
            if taken:
                gap = {o: min(self.ring_dist(o, t) for t in taken) for o in free}
                best = max(gap.values())
                pool = [o for o, g in gap.items() if g == best]
            else:
                pool = free                                   # выбранных ещё нет: любое число
            self.picks[b] = random.choice(pool)
            self.trace(f"Бот {self.label(b)} выбрал {self.pick_label(self.picks[b])} "
                       "(равномерное деление кольца)")

    def _board(self, scores: dict, last, near: list) -> str:
        lines = ["🎯 **Будь ближе!**" + (f" · выпало: **{last}**" if last else "")]
        order = sorted(scores, key=lambda u: (-scores[u], self.names.get(u, "").casefold()))
        for u in order:
            mark = " ⬅️ +1" if u in near else ""
            lines.append(f"{self.nm(u)} (загадал {self.picks[u]}): **{scores[u]}/{self.GOAL}**{mark}")
        return "\n".join(lines)

    async def play(self) -> list:
        scores = {u: 0 for u in self.picks}
        board = await self.show(None, self._board(scores, None, []))
        rnd = 0
        while True:
            rnd += 1
            n = await self.roll(self.pick_max)
            dist = {u: self.ring_dist(p, n) for u, p in self.picks.items()}
            best = min(dist.values())
            near = [u for u, d in dist.items() if d == best]
            for u in near:
                scores[u] += 1
            self.trace(f"Раунд {rnd}: выпало {n}; ближайшая дистанция по кольцу {best}; "
                       f"очко получают: {', '.join(self.label(u) for u in near)}")
            for u in scores:
                self.trace(f"  {self.label(u)}: загадал {self.picks[u]}, "
                           f"расстояние по кольцу {dist[u]}, баллов {scores[u]}/{self.GOAL}")
            board = await self.show(board, self._board(scores, n, near))
            done = [u for u in near if scores[u] >= self.GOAL]
            if done:
                return done