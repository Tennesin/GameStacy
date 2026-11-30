"""Собственная БД: data/games/role_roulette.db. Миграции только ДОБАВЛЯТЬ новым элементом списка."""
from datetime import timedelta
import json

from config import GAMES_DATA_DIR
from core.db import connect

MIGRATIONS = [
    """
    CREATE TABLE sessions (
        session_id      INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id        INTEGER NOT NULL,
        channel_id      INTEGER NOT NULL,
        message_id      INTEGER,             -- сообщение с кнопкой «Играть»
        list_message_id INTEGER,             -- сообщение со списком; NULL, пока никто не нажал
        created_utc     TEXT NOT NULL
    );
    CREATE TABLE results (
        session_id INTEGER NOT NULL,
        uid        INTEGER NOT NULL,
        name       TEXT NOT NULL,            -- серверный ник на момент выдачи
        role_id    INTEGER NOT NULL,
        role_name  TEXT NOT NULL,
        PRIMARY KEY (session_id, uid)
    );
    """,
    """
    ALTER TABLE sessions ADD COLUMN roles TEXT NOT NULL DEFAULT '[]';        -- JSON-список ID ролей рулетки
    ALTER TABLE sessions ADD COLUMN preset TEXT NOT NULL DEFAULT 'default';  -- имя набора текстов
    """,
]

class Storage:
    def __init__(self, clock):
        self.clock = clock
        self.con = connect(GAMES_DATA_DIR / "role_roulette.db", MIGRATIONS)

    def create(self, guild_id: int, channel_id: int, roles: list, preset: str) -> int:
        with self.con:
            cur = self.con.execute(
                "INSERT INTO sessions (guild_id, channel_id, created_utc, roles, preset) "
                "VALUES (?, ?, ?, ?, ?)",
                (guild_id, channel_id, self.clock.now().isoformat(),
                 json.dumps([int(r) for r in roles]), preset))
        return cur.lastrowid

    def get(self, session_id: int):
        return self.con.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()

    def active(self) -> list:
        """Рулетки, чьи кнопки нужно восстановить после перезапуска."""
        return self.con.execute("SELECT * FROM sessions WHERE message_id IS NOT NULL").fetchall()

    def set_message(self, session_id: int, message_id: int):
        with self.con:
            self.con.execute("UPDATE sessions SET message_id=? WHERE session_id=?", (message_id, session_id))

    def set_list_message(self, session_id: int, message_id: int):
        with self.con:
            self.con.execute("UPDATE sessions SET list_message_id=? WHERE session_id=?",
                             (message_id, session_id))

    def delete(self, session_id: int):
        with self.con:
            self.con.execute("DELETE FROM results WHERE session_id=?", (session_id,))
            self.con.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))

    def save_result(self, session_id: int, uid: int, name: str, role_id: int, role_name: str):
        """Человек уже в списке (например, роль потом сняли) - запись обновляется, место в списке сохраняется."""
        with self.con:
            self.con.execute(
                "INSERT INTO results (session_id, uid, name, role_id, role_name) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id, uid) DO UPDATE SET name=excluded.name, "
                "role_id=excluded.role_id, role_name=excluded.role_name",
                (session_id, uid, name, role_id, role_name))

    def results(self, session_id: int) -> list:
        """В порядке первого нажатия."""
        return self.con.execute(
            "SELECT * FROM results WHERE session_id=? ORDER BY rowid", (session_id,)).fetchall()

    def purge(self, days: int = 30) -> int:
        """Удаляет рулетки старше N дней вместе с результатами. Возвращает их число."""
        cutoff = (self.clock.now() - timedelta(days=days)).isoformat()
        with self.con:
            ids = [r[0] for r in self.con.execute(
                "SELECT session_id FROM sessions WHERE created_utc <= ?", (cutoff,))]
            for sid in ids:
                self.con.execute("DELETE FROM results WHERE session_id=?", (sid,))
                self.con.execute("DELETE FROM sessions WHERE session_id=?", (sid,))
        return len(ids)