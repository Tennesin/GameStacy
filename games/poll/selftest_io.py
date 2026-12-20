"""Проверка хранилища опроса (позже здесь же картинка и тексты). Запуск из корня проекта:
    python -m games.poll.selftest_io"""
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .logic import Candidate
from .models import PollScript
from .storage import Storage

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

def main():
    for test in (test_scripts, test_poll, test_anonymous, test_purge):
        with_storage(test)
    print("Все проверки пройдены.")

if __name__ == "__main__":
    main()