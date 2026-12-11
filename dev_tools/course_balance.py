"""Баланс баффа «Концентрация»: считает цены так, чтобы каждый следующий тир был выгоднее на STEP."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from games.worker import rules as R

KIND = "learning"
LAMBDA = 0.5         # доля времени урока, которая вытесняет продуктивные часы
STEP = 0.12          # на сколько каждый следующий тир выгоднее по E (10-15 %)
ANCHOR = "learning_4"  # цена этого курса не меняется

def net(c) -> float:
    return c["power"] * c["hours"] - LAMBDA * c["lesson"]

def main():
    tiers = [(k, c) for k, c in R.COURSES.items() if c["kind"] == KIND]
    tiers.sort(key=lambda kv: kv[1]["power"])
    anchor = dict(tiers)[ANCHOR]
    e_anchor = anchor["cost"] / net(anchor)
    last = len(tiers) - 1
    print(f"{'код':<12}{'чистыми':>9}{'цена сейчас':>13}{'E сейчас':>10}{'цена цель':>11}{'E цель':>8}")
    for i, (code, c) in enumerate(tiers):
        e_goal = e_anchor / ((1 - STEP) ** (last - i))
        goal = round(e_goal * net(c))
        print(f"{code:<12}{net(c):>9.2f}{c['cost']:>13}{c['cost'] / net(c):>10.1f}{goal:>11}{e_goal:>8.1f}")

if __name__ == "__main__":
    main()