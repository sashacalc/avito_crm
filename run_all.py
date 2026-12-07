import asyncio
import logging
from pathlib import Path

from bot_accounting.main import main as run_accounting_bot
from bot_avito.main import main as run_avito_bot
from core.config import load_settings
from core.db import Database
from worker.main import main as run_worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("runner")


async def bootstrap_storage() -> None:
    cfg = load_settings()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.fsm_avito_db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.fsm_accounting_db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.backup_dir.mkdir(parents=True, exist_ok=True)

    schema_path = Path("migrations/schema_v2.sql")
    if schema_path.exists():
        db = Database(cfg.db_path)
        await db.init_schema(schema_path)
        log.info("Database schema verified at %s", cfg.db_path)


async def main() -> None:
    await bootstrap_storage()
    log.info("Starting Accounting Bot, Avito Bot, and Background Worker...")
    await asyncio.gather(
        run_accounting_bot(),
        run_avito_bot(),
        run_worker(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Shutdown complete.")