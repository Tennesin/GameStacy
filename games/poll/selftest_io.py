"""Проверка хранилища опроса (позже здесь же картинка и тексты). Запуск из корня проекта:
    python -m games.poll.selftest_io"""
import io
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from .logic import Candidate
from .models import PollScript
from .render import W, WinnerToken, clean_text, render_result
from .storage import Storage
from .texts import board_text, result_texts, stats_line, total_line, vote_answer

U = [100000000000000000 + i for i in range(1, 7)]               # шесть «людей»

class FakeClock:
    def now(self):
        return datetime.now(timezone.utc)

def ends() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=1)

def make_script(name: str = "best", anonymous: bool = True) -> PollScript:
    return PollScript(name, "Лучший игрок", "Кто лучший?", anonymous, [U[0], U[1], U[2]], [])

def cands() -> list:
    return [Candidate(U[2], "борис", "boris", "https://cdn.discordapp.com/c.png"),
            Candidate(U[0], "Анна", "anna", ""),
            Candidate(U[1], "Вера", "vera", "")]

def with_storage(test):
    """Каждая проверка получает свою чистую базу."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = Storage(FakeClock(), Path(tmp) / "p.db")
        try:
            test(st)
        finally:
            st.con.close()

def test_scripts(st):
    first = st.import_script(make_script("best"))
    again = st.import_script(PollScript("BEST", "Другое", "Другой текст", False, [U[0]], []))
    assert first == again                                           # имя без учёта регистра: повтор обновляет
    assert [r["name"] for r in st.list_scripts()] == ["BEST"]
    assert PollScript.from_json(st.get_script("Best")["json"]).title == "Другое"
    st.import_script(make_script("alpha"))
    assert [r["name"] for r in st.list_scripts()] == ["alpha", "BEST"]
    assert st.delete_script("ALPHA") and not st.delete_script("alpha")
    assert st.get_script("alpha") is None
    print("сценарии: OK")

def test_poll(st):
    when = ends()
    pid = st.create_poll(1, 10, make_script("open", anonymous=False), when, cands())
    assert st.active() == []                                        # сообщения ещё нет: восстанавливать нечего
    st.set_message(pid, 555)
    assert [r["poll_id"] for r in st.active()] == [pid]
    row = st.get(pid)
    assert row["status"] == "open" and row["title"] == "Лучший игрок" and not row["anonymous"]
    assert Storage.ends_of(row) == when.replace(microsecond=0)
    assert [c.name for c in st.candidates(pid)] == ["Анна", "борис", "Вера"]
    assert st.counts(pid) == {U[0]: 0, U[1]: 0, U[2]: 0}
    st.set_page(pid, 2)
    assert st.get(pid)["page"] == 2

    assert st.vote(pid, U[3], "Игорь", U[0]) == "ok"                # голосует тот, кого нет в списке кандидатов
    assert st.vote(pid, U[3], "Игорь", U[1]) == "voted"
    assert st.vote(pid, U[0], "Анна", U[0]) == "self"
    assert st.vote(pid, U[4], "Олег", U[5]) == "unknown"            # такого кандидата нет
    assert not st.has_voted(pid, U[4])                              # неудачные попытки ничего не записали
    assert st.vote(pid, U[0], "Анна", U[1]) == "ok"
    assert st.vote(pid, U[1], "Вера", U[0]) == "ok"
    assert st.counts(pid) == {U[0]: 2, U[1]: 1, U[2]: 0}
    assert st.voted_count(pid) == 3 and st.has_voted(pid, U[3])
    assert st.ballots(pid) == [(U[0], "Анна", U[1]), (U[1], "Вера", U[0]), (U[3], "Игорь", U[0])]
    assert st.vote(9999, U[4], "Олег", U[0]) == "unknown"           # нет такого опроса

    assert st.finish(pid, "done") and not st.finish(pid, "stopped") and not st.abort(pid, "error")
    assert st.get(pid)["status"] == "closed" and st.get(pid)["result"] == "done"
    assert st.vote(pid, U[4], "Олег", U[0]) == "closed"
    assert st.counts(pid)[U[0]] == 2 and st.active() == []
    print("опрос и голосование: OK")

def test_anonymous(st):
    pid = st.create_poll(1, 10, make_script("secret", anonymous=True), ends(), cands())
    st.set_message(pid, 556)
    assert st.vote(pid, U[3], "Игорь", U[0]) == "ok"
    assert st.vote(pid, U[1], "Вера", U[0]) == "ok"
    assert st.vote(pid, U[0], "Анна", U[1]) == "ok"
    rows = st.con.execute("SELECT name, target_id FROM voters WHERE poll_id=?", (pid,)).fetchall()
    assert len(rows) == 3 and all(r["name"] is None and r["target_id"] is None for r in rows)
    assert st.ballots(pid) == []
    assert st.counts(pid) == {U[0]: 2, U[1]: 1, U[2]: 0}
    assert st.vote(pid, U[3], "Игорь", U[2]) == "voted"             # повторный голос невозможен и тут
    assert st.abort(pid, "error") and not st.finish(pid)
    assert st.get(pid)["status"] == "aborted" and st.vote(pid, U[4], "Олег", U[0]) == "closed"
    print("анонимность: OK")

def test_deadline(st):
    late = st.create_poll(1, 10, make_script("late"), datetime.now(timezone.utc) - timedelta(seconds=5), cands())
    st.set_message(late, 701)
    assert st.vote(late, U[3], "Игорь", U[0]) == "closed"           # срок вышел, а таймер ещё не закрыл опрос
    assert st.counts(late)[U[0]] == 0 and not st.has_voted(late, U[3])
    assert st.finish(late) and st.get(late)["status"] == "closed"
    print("срок: OK")

def test_purge(st):
    done = st.create_poll(1, 10, make_script("done", False), ends(), cands())
    st.set_message(done, 601)
    st.vote(done, U[3], "Игорь", U[0])
    st.finish(done)
    broken = st.create_poll(1, 10, make_script("broken"), ends(), cands())
    st.set_message(broken, 602)
    st.abort(broken, "error")
    orphan = st.create_poll(1, 10, make_script("orphan"), ends(), cands())      # сообщение так и не отправили
    live = st.create_poll(1, 10, make_script("live"), ends(), cands())
    st.set_message(live, 603)
    assert st.purge(30) == 0                                        # свежее не трогаем
    assert st.purge(0) == 3
    assert st.get(live) is not None and all(st.get(p) is None for p in (done, broken, orphan))
    for table in ("candidates", "voters"):
        left = st.con.execute(f"SELECT COUNT(*) FROM {table} WHERE poll_id IN (?, ?, ?)",
                              (done, broken, orphan)).fetchone()[0]
        assert left == 0, table
    print("уборка: OK")

def test_texts():
    g = {"poll_id": 99999, "title": "Т" * 60, "body": "Ы" * 1000, "anonymous": 1, "status": "open"}
    items = [Candidate(U[0] + i, "*" * 32, "u", "") for i in range(6)]       # «*» экранируется: 64 символа на ник
    text = board_text(g, items, 0, 34, 200, 1893456000)
    assert len(text) <= 1990 and "Голосовать" in text and "<t:1893456000:R>" in text   # хвост не обрезан
    closed = board_text({**g, "status": "closed"}, [], 0, 1, 7, 1893456000)
    assert "завершён" in closed and "Кандидаты" not in closed
    assert "ошибк" in board_text({**g, "status": "aborted"}, [], 0, 1, 0, 1893456000)
    assert "принят" in vote_answer("ok", "Анна")
    assert all(vote_answer(v, "Анна") for v in ("voted", "closed", "self", "unknown", "?"))

    names = {U[0]: "Анна", U[1]: "Вера", U[2]: "борис"}
    anon = result_texts(7, "Лучший", True, names, {U[0]: 2, U[1]: 1, U[2]: 0}, [])
    assert len(anon) == 1 and "Анна" in anon[0] and "66,7%" in anon[0]
    assert "Вера" not in anon[0] and "кто за кого" not in anon[0]            # анонимно: только победитель
    ballots = [(U[3], "Игорь", U[0]), (U[4], "Олег", U[0]), (U[1], "Вера", U[1])]
    shown = "\n".join(result_texts(7, "Лучший", False, names, {U[0]: 2, U[1]: 1, U[2]: 0}, ballots))
    assert "Игорь, Олег" in shown and "кто за кого" in shown.lower()
    tie = result_texts(7, "Лучший", True, names, {U[0]: 2, U[1]: 2, U[2]: 0}, [])[0]
    assert "Ничья" in tie and "по 2 голоса" in tie and "Анна" in tie and "Вера" in tie
    assert "победителя нет" in result_texts(7, "Лучший", True, names, {U[0]: 0, U[1]: 0}, [])[0]
    big = [(10 ** 17 + i, f"Избиратель {i:03d} " + "я" * 20, U[0]) for i in range(150)]
    parts = result_texts(1, "X", False, names, {U[0]: 150, U[1]: 0, U[2]: 0}, big)
    assert len(parts) > 1 and all(len(p) <= 1990 for p in parts)
    print("тексты: OK")

def fake_avatar(color) -> bytes:
    im = Image.new("RGB", (256, 256), color)
    ImageDraw.Draw(im).ellipse((68, 40, 188, 160), fill=(255, 255, 255))
    ImageDraw.Draw(im).ellipse((28, 150, 228, 330), fill=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()

def test_render():
    assert clean_text("Анна 😀🔥  ❤️ <:x:123456789012345678>") == "Анна"
    assert clean_text("") == "" and clean_text(None) == ""
    assert stats_line({"top": 5, "percent": "50%"}, False) == "5 голосов · 50%"
    assert stats_line({"top": 2, "percent": "40%"}, True) == "по 2 голоса · 40% у каждого"
    assert total_line(10) == "Всего проголосовало: 10"
    try:
        render_result("x", [], "", "")
        raise AssertionError("пустой список победителей должен отклоняться")
    except ValueError:
        pass

    def win(i, name, color=None):
        return WinnerToken(U[0] + i, name, fake_avatar(color) if color else None)

    colors = [(200, 80, 80), (80, 160, 220), (90, 190, 120), (230, 190, 60), (170, 110, 220)]
    four = [win(i, n, colors[i]) for i, n in enumerate(("Анна", "Борис", "Вера", "Глеб"))]
    cases = {
        "1_single": ("Лучший игрок", [win(0, "Анна", colors[0])], "5 голосов · 50%", "Всего проголосовало: 10", 0),
        "2_no_avatar": ("Лучший игрок", [win(1, "Борис")], "1 голос · 100%", "Всего проголосовало: 1", 0),
        "3_tie2": ("Лучший игрок", four[:2], "по 2 голоса · 40% у каждого", "Всего проголосовало: 5", 0),
        "4_tie3": ("Лучший игрок", four[:3], "по 2 голоса · 33,3% у каждого", "Всего проголосовало: 6", 0),
        "5_tie4": ("Лучший игрок", four, "по 2 голоса · 25% у каждого", "Всего проголосовало: 8", 0),
        "6_tie_extra": ("Лучший игрок", four, "по 2 голоса · 12,5% у каждого", "Всего проголосовало: 16", 3),
        "7_long": ("Самый невероятно длинный и подробный вопрос года среди всех", [win(0, "Анна", colors[0])],
                   "5 голосов · 50%", "Всего проголосовало: 10", 0),
        "8_emoji": ("Итоги 🏆 года", [win(2, "Вера 😀🔥✨ " + "Я" * 40, colors[2])],
                    "5 голосов · 50%", "Всего проголосовало: 10", 0),
        "9_oneword": ("Ы" * 60, [win(3, "Глеб", colors[3])], "5 голосов · 50%", "Всего проголосовало: 10", 0),
    }
    out = Path("poll_preview")
    out.mkdir(exist_ok=True)
    for name, (title, winners, stats, total, extra) in cases.items():
        png = render_result(title, winners, stats, total, extra)
        assert png[:4] == b"\x89PNG"
        w, h = Image.open(io.BytesIO(png)).size
        assert w == W and 300 <= h <= 1400, (name, w, h)
        (out / f"{name}.png").write_bytes(png)
        print(f"  {name}.png: {w}x{h}, {len(png) // 1024} КБ")
    print("картинка итога: OK")

def main():
    for test in (test_scripts, test_poll, test_anonymous, test_deadline, test_purge):
        with_storage(test)
    test_texts()
    test_render()
    print("Все проверки пройдены. Картинки: poll_preview/")

if __name__ == "__main__":
    main()