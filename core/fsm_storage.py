import json
from pathlib import Path
from typing import Any, Dict, Optional

import aiosqlite
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey


class SQLiteFSMStorage(BaseStorage):
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[aiosqlite.Connection] = None

    async def _get_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            self._conn = await aiosqlite.connect(self.db_path)
            await self._conn.execute("PRAGMA journal_mode = WAL;")
            await self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fsm_states (
                    key   TEXT PRIMARY KEY,
                    state TEXT,
                    data  TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            await self._conn.commit()
        return self._conn

    @staticmethod
    def _make_key(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.thread_id or 0}"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        conn = await self._get_conn()
        state_str = state.state if isinstance(state, State) else state
        k = self._make_key(key)
        await conn.execute(
            """
            INSERT INTO fsm_states (key, state) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET state = excluded.state
            """,
            (k, state_str),
        )
        await conn.commit()

    async def get_state(self, key: StorageKey) -> Optional[str]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT state FROM fsm_states WHERE key = ?", (self._make_key(key),)
        ) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def set_data(self, key: StorageKey, data: Dict[str, Any]) -> None:
        conn = await self._get_conn()
        k = self._make_key(key)
        await conn.execute(
            """
            INSERT INTO fsm_states (key, data) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET data = excluded.data
            """,
            (k, json.dumps(data, ensure_ascii=False)),
        )
        await conn.commit()

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        conn = await self._get_conn()
        async with conn.execute(
            "SELECT data FROM fsm_states WHERE key = ?", (self._make_key(key),)
        ) as cur:
            row = await cur.fetchone()
        if not row or not row[0]:
            return {}
        return json.loads(row[0])

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None