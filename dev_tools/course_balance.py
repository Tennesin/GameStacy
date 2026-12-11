"""Баланс курсов больницы (баффов): считает цены так, чтобы в каждом виде баффа
следующий тир был выгоднее предыдущего на STEP. Ничего не меняет, только печатает таблицы.
Новые цены переносятся в games/worker/rules.py (COURSES) вручную.

Запуск из корня проекта:  python dev_tools/course_balance.py

Модель. Все три баффа ускоряют время, поэтому приводятся к «множителю на активные часы» p_eff:
  learning  - работа и учёба идут быстрее на p:                 p_eff = p
  stamina   - расход энергии x(1-p), запас времени 1/(1-p):     p_eff = ENERGY_BOUND * p/(1-p)
  recovery  - сон короче в (1+p) раз, выигрыш часов сна:        p_eff = (SLEEP_H_DAY/ACTIVE_H_DAY) * p/(1+p)
Чистая польза = p_eff * hours - LAMBDA * lesson;  E = цена / чистая польза (меньше - выгоднее).
Якорь вида - текущая цена верхнего тира: её меняйте в rules.py, если хотите сдвинуть весь вид."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from games.worker import rules as R

# ---------- Допущения модели ----------
LAMBDA = 0.5            # доля времени занятия, которая вытесняет полезные часы
ACTIVE_H_DAY = 8.0      # часов работы, учёбы и дороги в сутки (средний игрок)
SLEEP_H_DAY = 4.0       # часов сна в сутки
ENERGY_BOUND = 0.7      # доля случаев, когда игрока ограничивает именно энергия (для выносливости)

# ---------- Цель ----------
STEP = 0.12             # на сколько каждый следующий тир выгоднее по E (10-15 %)
BAND = (0.08, 0.17)     # допустимый шаг с учётом округления цен; вне диапазона ставится «!»
MIN_PRICE = 5           # ниже этой цены курс не опускается
EQUALIZE_KINDS = False  # True: верхний тир каждого вида приводится к E вида REFERENCE_KIND
REFERENCE_KIND = "learning"

def boost(kind: str, power: float) -> float:
    """Эквивалентное ускорение активных часов. Новый вид баффа: добавьте формулу сюда."""
    if kind == "learning":
        return power
    if kind == "stamina":
        return ENERGY_BOUND * power / (1 - power)
    if kind == "recovery":
        return SLEEP_H_DAY / ACTIVE_H_DAY * power / (1 + power)
    raise KeyError(f"Нет формулы для вида баффа «{kind}»: добавьте её в boost().")

def net(c: dict) -> float:
    return boost(c["kind"], c["power"]) * c["hours"] - LAMBDA * c["lesson"]

def fmt_step(step) -> str:
    if step is None:
        return "-"
    mark = "" if BAND[0] <= step <= BAND[1] else " !"
    return f"{step * 100:.0f}%{mark}"

def main():
    by_kind: dict = {}
    for code, c in R.COURSES.items():
        by_kind.setdefault(c["kind"], []).append((code, c))
    for tiers in by_kind.values():
        tiers.sort(key=lambda kv: kv[1]["power"])

    ref_e = None
    ref = by_kind.get(REFERENCE_KIND)
    if ref and net(ref[-1][1]) > 0:
        ref_e = ref[-1][1]["cost"] / net(ref[-1][1])

    summary = []
    for kind, tiers in by_kind.items():
        top = tiers[-1][1]
        if net(top) <= 0:
            print(f"\n=== {kind}: верхний тир не окупает время занятия, расчёт невозможен ===")
            continue
        e_top = ref_e if (EQUALIZE_KINDS and ref_e) else top["cost"] / net(top)
        last = len(tiers) - 1

        print(f"\n=== {R.BUFF_KINDS.get(kind, kind)} ({kind}) ===")
        print(f"{'код':<12}{'чистыми':>9}{'цена':>7}{'E':>8}{'шаг':>9}{'цель':>8}{'E цель':>9}")
        prev_now = None
        for i, (code, c) in enumerate(tiers):
            n = net(c)
            if n <= 0:
                print(f"{code:<12}{n:>9.2f}{c['cost']:>7}   не окупает время занятия: "
                      "увеличьте power / hours или уменьшите lesson")
                prev_now = None
                continue
            e_now = c["cost"] / n
            step_now = None if prev_now is None else 1 - e_now / prev_now
            e_goal = e_top / ((1 - STEP) ** (last - i))
            goal = max(MIN_PRICE, round(e_goal * n))
            print(f"{code:<12}{n:>9.2f}{c['cost']:>7}{e_now:>8.1f}{fmt_step(step_now):>9}"
                  f"{goal:>8}{e_goal:>9.1f}")
            prev_now = e_now
        summary.append((kind, top["cost"] / net(top)))

    print("\n=== Сравнение видов по верхнему тиру (E: м. за эквивалентный час, меньше - выгоднее) ===")
    base = dict(summary).get(REFERENCE_KIND)
    for kind, e in summary:
        ratio = f"  (x{e / base:.1f} к «{REFERENCE_KIND}»)" if base else ""
        print(f"  {kind:<10}{e:>7.1f}{ratio}")
    if EQUALIZE_KINDS:
        print("  Включён EQUALIZE_KINDS: цели верхних тиров приведены к одному E.")

if __name__ == "__main__":
    main()