import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot

from core.avito_client import AvitoClient
from core.config import Settings, load_settings
from core.crypto import SecretCipher
from core.db import Database
from core.repositories.avito_repo import AvitoRepository

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("worker")


def _run_sqlite_backup(src_path: Path, backup_dir: Path, keep_last: int = 14) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    dst_path = backup_dir / f"crm_v2_{ts}.db"

    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    backups = sorted(backup_dir.glob("crm_v2_*.db"))
    for old in backups[:-keep_last]:
        old.unlink(missing_ok=True)
    return dst_path


async def notify_account(bot: Bot, repo: AvitoRepository, account_id: int, text: str) -> None:
    if not bot:
        return
    for tg_id in await repo.get_account_recipients(account_id):
        try:
            await bot.send_message(tg_id, text)
        except Exception as exc:
            log.warning("Worker alert failed for %s: %s", tg_id, exc)


async def jobs_loop(repo: AvitoRepository, cipher: SecretCipher, bot: Bot) -> None:
    log.info("Outbox sync_jobs consumer started")
    while True:
        try:
            job = await repo.claim_next_job()
            if not job:
                await asyncio.sleep(2)
                continue

            accounts = {a["id"]: a for a in await repo.get_configured_accounts()}
            acc = accounts.get(job["account_id"])
            if not acc:
                await repo.finish_job(job["id"], ok=False, error="Account not configured")
                continue

            client = AvitoClient(
                client_id=acc["avito_client_id"],
                client_secret=cipher.decrypt(acc["avito_client_secret_enc"]),
                user_id=acc["avito_user_id"],
            )
            try:
                if job["job_type"] == "push_stock":
                    product_id = int(job["payload"]["product_id"])
                    target = await repo.get_stock_push_targets(acc["id"], product_id)
                    if not target or not target["item_ids"]:
                        await repo.finish_job(job["id"], ok=True)
                        continue

                    qty = int(target["product"]["total_quantity"])
                    item_ids = target["item_ids"]
                    await client.update_stock({iid: qty for iid in item_ids})
                    verified = await client.get_stock_info(item_ids, strong_consistency=True)

                    mismatches = [
                        f"{iid} (expected {qty}, got {verified.get(iid, {}).get('quantity')})"
                        for iid in item_ids
                        if verified.get(iid, {}).get("quantity") != qty
                    ]
                    if mismatches:
                        err = "Stock verification mismatch: " + ", ".join(mismatches)
                        await repo.finish_job(job["id"], ok=False, error=err)
                        await notify_account(
                            bot, repo, acc["id"], f"Stock sync warning ({target['product']['name']}):\n{err}"
                        )
                    else:
                        await repo.finish_job(job["id"], ok=True)
                else:
                    await repo.finish_job(job["id"], ok=False, error=f"Unsupported job_type {job['job_type']}")
            except Exception as exc:
                await repo.finish_job(job["id"], ok=False, error=str(exc))
                log.exception("Job %s failed", job["id"])
            finally:
                await client.close()

        except Exception as exc:
            log.exception("jobs_loop error: %s", exc)
            await asyncio.sleep(5)


async def hourly_stats_loop(repo: AvitoRepository, cipher: SecretCipher, settings: Settings) -> None:
    tz = ZoneInfo(settings.timezone)
    log.info("Hourly stats/v2 sync loop started (tz=%s)", settings.timezone)

    while True:
        try:
            accounts = await repo.get_configured_accounts()
            today_msk = datetime.now(tz).date()
            yesterday_msk = today_msk - timedelta(days=1)

            for acc in accounts:
                client = AvitoClient(
                    client_id=acc["avito_client_id"],
                    client_secret=cipher.decrypt(acc["avito_client_secret_enc"]),
                    user_id=acc["avito_user_id"],
                )
                try:
                    items = await client.get_all_items()
                    await repo.upsert_items(acc["id"], items)

                    g_today = await client.get_items_stats_v2(
                        today_msk.isoformat(), today_msk.isoformat()
                    )
                    await repo.upsert_daily_item_stats(acc["id"], today_msk.isoformat(), g_today)

                    # Strict Avito limit: 1 req/min on /stats/v2/accounts/{user_id}/items
                    await asyncio.sleep(62)

                    g_yest = await client.get_items_stats_v2(
                        yesterday_msk.isoformat(), yesterday_msk.isoformat()
                    )
                    await repo.upsert_daily_item_stats(acc["id"], yesterday_msk.isoformat(), g_yest)
                    log.info("Synced stats/v2 for account_id=%s (%s, %s)", acc["id"], yesterday_msk, today_msk)
                except Exception as exc:
                    log.exception("Stats sync failed for account_id=%s: %s", acc["id"], exc)
                finally:
                    await client.close()
        except Exception as exc:
            log.exception("hourly_stats_loop error: %s", exc)

        await asyncio.sleep(3600)


async def nightly_backup_loop(settings: Settings) -> None:
    while True:
        try:
            out = await asyncio.to_thread(_run_sqlite_backup, settings.db_path, settings.backup_dir)
            log.info("SQLite backup created: %s", out)
        except Exception as exc:
            log.exception("Backup failed: %s", exc)
        await asyncio.sleep(86400)


async def main() -> None:
    settings = load_settings()
    db = Database(settings.db_path)
    repo = AvitoRepository(db)
    cipher = SecretCipher(settings.avito_fernet_key)
    bot = Bot(token=settings.avito_bot_token) if settings.avito_bot_token else None

    try:
        await asyncio.gather(
            jobs_loop(repo, cipher, bot),
            hourly_stats_loop(repo, cipher, settings),
            nightly_backup_loop(settings),
        )
    finally:
        if bot:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())