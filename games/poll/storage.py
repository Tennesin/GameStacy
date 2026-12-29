"""Собственная БД игры: data/games/poll.db."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from config import GAMES_DATA_DIR
from core.db import connect
from .logic import Candidate, check_vote, sort_candidates
from .models import PollScript

UTC = timezone.utc

MIGRATIONS = [
    """
    CREATE TABLE scripts (                    -- сценарии, импортированные с ПК
        script_id   INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
        json        TEXT NOT NULL,
        created_utc TEXT NOT NULL,
        updated_utc TEXT NOT NULL
    );
    CREATE TABLE polls (
        poll_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER NOT NULL,
        channel_id  INTEGER NOT NULL,         -- где лежит сообщение опроса
        message_id  INTEGER,
        script_name TEXT NOT NULL,            -- копия на момент запуска
        title       TEXT NOT NULL,            -- копия на момент запуска
        body        TEXT NOT NULL,            -- копия на момент запуска (текст опроса)
        anonymous   INTEGER NOT NULL,         -- копия на момент запуска
        status      TEXT NOT NULL,            -- open / closed / aborted
        ends_utc    TEXT NOT NULL,            -- когда опрос закончится (UTC, до секунды)
        page        INTEGER NOT NULL DEFAULT 0,   -- общая страница списка кандидатов на табло
        result      TEXT,                     -- done / stopped / error ...
        created_utc TEXT NOT NULL,
        updated_utc TEXT NOT NULL
    );
    CREATE TABLE candidates (                 -- снимок кандидатов на момент запуска
        poll_id    INTEGER NOT NULL,
        uid        INTEGER NOT NULL,
        name       TEXT NOT NULL,             -- ник на сервере
        username   TEXT NOT NULL DEFAULT '', -- оригинальный ник
        avatar_url TEXT NOT NULL DEFAULT '',
        votes      INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (poll_id, uid)
    );
    CREATE TABLE voters (                     -- кто уже проголосовал
        poll_id   INTEGER NOT NULL,
        voter_id  INTEGER NOT NULL,
        name      TEXT,                       -- ник голосующего; NULL у анонимного опроса
        target_id INTEGER,                    -- за кого; NULL у анонимного опроса
        PRIMARY KEY (poll_id, voter_id)
    ) WITHOUT ROWID;
    CREATE INDEX ix_poll_status ON polls (status);
    """,
    """
    ALTER TABLE polls ADD COLUMN background TEXT;   -- копия фона сценария (base64 JPEG); NULL - стандартный фон
    """,
    """
    ALTER TABLE polls ADD COLUMN emoji TEXT;        -- копия значка сценария; NULL - стандартный
    """,
    """
    ALTER TABLE polls ADD COLUMN revocable INTEGER NOT NULL DEFAULT 0;   -- 1: анонимный опрос, голос можно снять
    """,
]

_POLL_FIELDS = {"message_id", "page", "status", "result"}

class Storage:
    def __init__(self, clock, path: Optional[Path] = None):
        self.clock = clock
        self.con = connect(path or (GAMES_DATA_DIR / "poll.db"), MIGRATIONS)

    def _now(self) -> str:
        return self.clock.now().isoformat()

    # ---------- Сценарии ----------

    def import_script(self, script: PollScript) -> int:
        """Кладёт проверенный сценарий в список. Одно имя (без учёта регистра) - один сценарий: повтор
        обновляет его. Проверку validate() делает тот, кто импортирует."""
        now = self._now()
        with self.con:
            self.con.execute(
                "INSERT INTO scripts (name, json, created_utc, updated_utc) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET name=excluded.name, json=excluded.json, "
                "updated_utc=excluded.updated_utc",
                (script.script, script.to_json(), now, now))
        return self.con.execute("SELECT script_id FROM scripts WHERE name=?", (script.script,)).fetchone()[0]

    def get_script(self, name: str):
        return self.con.execute("SELECT * FROM scripts WHERE name=?", (str(name).strip(),)).fetchone()

    def list_scripts(self) -> list:
        return self.con.execute("SELECT script_id, name, json FROM scripts ORDER BY name").fetchall()

    def delete_script(self, name: str) -> bool:
        """Идущие опросы не страдают: всё нужное скопировано в сам опрос."""
        with self.con:
            cur = self.con.execute("DELETE FROM scripts WHERE name=?", (str(name).strip(),))
        return cur.rowcount > 0

    # ---------- Опросы ----------

    def _set(self, poll_id: int, **fields):
        bad = set(fields) - _POLL_FIELDS
        if bad:
            raise ValueError(f"Неизвестные поля опроса: {sorted(bad)}")
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.con:
            self.con.execute(f"UPDATE polls SET {cols}, updated_utc=? WHERE poll_id=?",
                             (*fields.values(), self._now(), poll_id))

    def create_poll(self, guild_id: int, channel_id: int, script: PollScript, ends: datetime,
                    candidates: list) -> int:
        """Опрос и снимок кандидатов одной транзакцией. Название, текст, значок и анонимность копируются в опрос."""
        now = self._now()
        ends_s = ends.astimezone(UTC).replace(microsecond=0).isoformat()
        with self.con:
            cur = self.con.execute(
                "INSERT INTO polls (guild_id, channel_id, script_name, title, body, anonymous, status, "
                "ends_utc, background, emoji, created_utc, updated_utc) "
                "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)",
                (guild_id, channel_id, script.script, script.title, script.text, int(script.anonymous),
                 ends_s, script.background or None, script.emoji or None, now, now))
            poll_id = cur.lastrowid
            self.con.executemany(
                "INSERT OR IGNORE INTO candidates (poll_id, uid, name, username, avatar_url) "
                "VALUES (?, ?, ?, ?, ?)",
                [(poll_id, c.uid, c.name, c.username, c.avatar_url or "") for c in candidates])
        return poll_id

    def get(self, poll_id: int):
        return self.con.execute("SELECT * FROM polls WHERE poll_id=?", (poll_id,)).fetchone()

    def active(self) -> list:
        """Идущие опросы с сообщением: их кнопки и таймеры нужно восстановить после перезапуска."""
        return self.con.execute(
            "SELECT * FROM polls WHERE message_id IS NOT NULL AND status='open' ORDER BY poll_id").fetchall()

    def closed(self) -> list:
        """Завершённые опросы (хранятся 30 дней, потом их удаляет purge)."""
        return self.con.execute("SELECT * FROM polls WHERE status='closed' ORDER BY poll_id").fetchall()

    @staticmethod
    def ends_of(row) -> datetime:
        """Момент окончания (UTC, с часовым поясом)."""
        return datetime.fromisoformat(row["ends_utc"])

    def set_message(self, poll_id: int, message_id: int):
        self._set(poll_id, message_id=message_id)

    def set_page(self, poll_id: int, page: int):
        self._set(poll_id, page=max(0, int(page)))

    def set_ends(self, poll_id: int, ends: datetime) -> bool:
        """Меняет срок ИДУЩЕГО опроса. False - опрос уже не идёт."""
        ends_s = ends.astimezone(UTC).replace(microsecond=0).isoformat()
        with self.con:
            cur = self.con.execute(
                "UPDATE polls SET ends_utc=?, updated_utc=? WHERE poll_id=? AND status='open'",
                (ends_s, self._now(), poll_id))
        return cur.rowcount > 0

    def _forget_choices(self, poll_id: int):
        """Стирает связь «кто за кого» у анонимного опроса. Вызывать внутри транзакции."""
        self.con.execute(
            "UPDATE voters SET target_id=NULL WHERE poll_id=? "
            "AND poll_id IN (SELECT poll_id FROM polls WHERE anonymous=1)", (poll_id,))

    def finish(self, poll_id: int, result: str = "done") -> bool:
        """Закрывает ИДУЩИЙ опрос (время вышло или остановлен командой)."""
        with self.con:
            cur = self.con.execute(
                "UPDATE polls SET status='closed', result=?, updated_utc=? WHERE poll_id=? AND status='open'",
                (result, self._now(), poll_id))
            if cur.rowcount > 0:
                self._forget_choices(poll_id)
        return cur.rowcount > 0

    def abort(self, poll_id: int, reason: str) -> bool:
        """Аварийное закрытие (техническая ошибка). False - опрос уже не идёт."""
        with self.con:
            cur = self.con.execute(
                "UPDATE polls SET status='aborted', result=?, updated_utc=? WHERE poll_id=? AND status='open'",
                (reason, self._now(), poll_id))
            if cur.rowcount > 0:
                self._forget_choices(poll_id)
        return cur.rowcount > 0

    # ---------- Кандидаты и голоса ----------

    def candidates(self, poll_id: int) -> list:
        """Снимок кандидатов по алфавиту."""
        rows = self.con.execute(
            "SELECT uid, name, username, avatar_url FROM candidates WHERE poll_id=?", (poll_id,)).fetchall()
        return sort_candidates([Candidate(r["uid"], r["name"], r["username"], r["avatar_url"]) for r in rows])

    def counts(self, poll_id: int) -> dict:
        """{ID кандидата: голосов}. Кандидаты без голосов тоже есть (с нулём)."""
        return {r["uid"]: r["votes"] for r in
                self.con.execute("SELECT uid, votes FROM candidates WHERE poll_id=?", (poll_id,))}

    def has_voted(self, poll_id: int, voter_id: int) -> bool:
        return self.con.execute("SELECT 1 FROM voters WHERE poll_id=? AND voter_id=?",
                                (poll_id, voter_id)).fetchone() is not None

    def voted_count(self, poll_id: int) -> int:
        return self.con.execute("SELECT COUNT(*) FROM voters WHERE poll_id=?", (poll_id,)).fetchone()[0]

    def vote(self, poll_id: int, voter_id: int, voter_name: str, target_id: int) -> str:
        """Записывает голос одной транзакцией (отметка голосующего и счётчик вместе).
        Выбор хранится, пока опрос идёт (чтобы голос можно было снять); у анонимного стирается при закрытии."""
        with self.con:
            poll = self.con.execute(
                "SELECT status, anonymous, ends_utc FROM polls WHERE poll_id=?", (poll_id,)).fetchone()
            if poll is None:
                return "unknown"
            if poll["status"] != "open" or datetime.fromisoformat(poll["ends_utc"]) <= self.clock.now():
                return "closed"                      # срок вышел, а таймер ещё не закрыл опрос
            ids = {r[0] for r in self.con.execute("SELECT uid FROM candidates WHERE poll_id=?", (poll_id,))}
            verdict = check_vote(voter_id, target_id, ids, self.has_voted(poll_id, voter_id))
            if verdict != "ok":
                return verdict
            self.con.execute("INSERT INTO voters (poll_id, voter_id, name, target_id) VALUES (?, ?, ?, ?)",
                             (poll_id, voter_id, None if poll["anonymous"] else voter_name, target_id))
            self.con.execute("UPDATE candidates SET votes = votes + 1 WHERE poll_id=? AND uid=?",
                             (poll_id, target_id))
        return "ok"

    def ballot(self, poll_id: int, voter_id: int):
        """Отметка голосующего (name, target_id) или None, если человек не голосовал.
        У анонимного опроса name всегда NULL, а target_id стирается при закрытии."""
        return self.con.execute("SELECT name, target_id FROM voters WHERE poll_id=? AND voter_id=?",
                                (poll_id, voter_id)).fetchone()

    def unvote(self, poll_id: int, voter_id: int) -> str:
        """Снимает голос одной транзакцией: 'ok' / 'unknown' / 'closed' / 'not_voted' / 'no_record'."""
        with self.con:
            poll = self.con.execute(
                "SELECT status, ends_utc FROM polls WHERE poll_id=?", (poll_id,)).fetchone()
            if poll is None:
                return "unknown"
            if poll["status"] != "open" or datetime.fromisoformat(poll["ends_utc"]) <= self.clock.now():
                return "closed"
            row = self.ballot(poll_id, voter_id)
            if row is None:
                return "not_voted"
            cur = self.con.execute(
                "UPDATE candidates SET votes = votes - 1 WHERE poll_id=? AND uid=? AND votes > 0",
                (poll_id, row["target_id"]))
            if cur.rowcount != 1:
                return "no_record"
            self.con.execute("DELETE FROM voters WHERE poll_id=? AND voter_id=?", (poll_id, voter_id))
        return "ok"

    def ballots(self, poll_id: int) -> list:
        """Кто за кого: [(ID голосующего, его ник, ID выбранного)] по алфавиту. У анонимного опроса пусто."""
        rows = self.con.execute(
            "SELECT voter_id, name, target_id FROM voters WHERE poll_id=? AND target_id IS NOT NULL "
            "AND poll_id IN (SELECT poll_id FROM polls WHERE anonymous=0)", (poll_id,)).fetchall()
        rows.sort(key=lambda r: ((r["name"] or "").casefold(), r["voter_id"]))
        return [(r["voter_id"], r["name"] or "", r["target_id"]) for r in rows]

    # ---------- Уборка ----------

    def purge(self, days: int = 30) -> int:
        """Удаляет закрытые опросы старше N дней вместе с кандидатами и голосами, а также «осиротевшие»
        (запись создана, сообщение так и не отправлено). Возвращает число удалённых опросов."""
        cutoff = (self.clock.now() - timedelta(days=days)).isoformat()
        with self.con:
            ids = [r[0] for r in self.con.execute(
                "SELECT poll_id FROM polls WHERE updated_utc <= ? AND "
                "(status IN ('closed', 'aborted') OR (status = 'open' AND message_id IS NULL))", (cutoff,))]
            for pid in ids:
                self.con.execute("DELETE FROM voters WHERE poll_id=?", (pid,))
                self.con.execute("DELETE FROM candidates WHERE poll_id=?", (pid,))
                self.con.execute("DELETE FROM polls WHERE poll_id=?", (pid,))
        return len(ids)