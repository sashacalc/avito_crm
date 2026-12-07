from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def session(self, write: bool = False) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(
            self.db_path, timeout=15.0, isolation_level=None
        ) as conn:
            await conn.execute("PRAGMA foreign_keys = ON;")
            await conn.execute("PRAGMA busy_timeout = 5000;")
            await conn.execute("PRAGMA synchronous = NORMAL;")
            conn.row_factory = aiosqlite.Row

            if write:
                await conn.execute("BEGIN IMMEDIATE;")
                try:
                    yield conn
                    if conn.in_transaction:
                        await conn.execute("COMMIT;")
                except Exception:
                    if conn.in_transaction:
                        await conn.execute("ROLLBACK;")
                    raise

            else:
                yield conn

    async def init_schema(self, schema_path: Path) -> None:
        async with aiosqlite.connect(self.db_path, timeout=15.0) as conn:
            await conn.execute("PRAGMA journal_mode = WAL;")
            await conn.execute("PRAGMA foreign_keys = ON;")
            version = (await (await conn.execute("PRAGMA user_version;")).fetchone())[0]
            if version == 0:
                await conn.executescript(schema_path.read_text(encoding="utf-8"))
                await conn.commit()