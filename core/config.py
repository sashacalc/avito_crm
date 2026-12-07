import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    db_path: Path
    fsm_avito_db_path: Path
    fsm_accounting_db_path: Path
    backup_dir: Path
    avito_fernet_key: Optional[str]
    avito_bot_token: str
    accounting_bot_token: str
    proxy_url: Optional[str]
    chat_poll_interval_sec: int
    review_poll_interval_sec: int
    max_cpx_bid_kop: int
    default_daily_limit_kop: int
    timezone: str


def load_settings() -> Settings:
    return Settings(
        db_path=Path(os.getenv("DB_PATH", "data/crm_v2.db")),
        fsm_avito_db_path=Path(os.getenv("FSM_AVITO_DB_PATH", "data/fsm_avito.db")),
        fsm_accounting_db_path=Path(os.getenv("FSM_ACCOUNTING_DB_PATH", "data/fsm_accounting.db")),
        backup_dir=Path(os.getenv("BACKUP_DIR", "backups")),
        avito_fernet_key=os.getenv("AVITO_FERNET_KEY") or None,
        avito_bot_token=os.getenv("AVITO_BOT_TOKEN", "").strip(),
        accounting_bot_token=os.getenv("ACCOUNTING_BOT_TOKEN", "").strip(),
        proxy_url=os.getenv("PROXY_URL") or None,
        chat_poll_interval_sec=int(os.getenv("CHAT_POLL_INTERVAL_SEC", "20")),
        review_poll_interval_sec=int(os.getenv("REVIEW_POLL_INTERVAL_SEC", "900")),
        max_cpx_bid_kop=int(os.getenv("AVITO_MAX_CPX_BID_RUB", "10")) * 100,
        default_daily_limit_kop=int(os.getenv("AVITO_DEFAULT_DAILY_LIMIT_RUB", "500")) * 100,
        timezone=os.getenv("TIMEZONE", "Europe/Moscow"),
    )
