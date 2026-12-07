from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet

import bot_accounting.handlers.avito_orders as ao_module
from core.avito_client import AvitoAPIError, AvitoClient
from core.crypto import SecretCipher


def make_avito_order(
    order_id: str = "55000000215676323",
    status: str = "delivered",
    chat_id: str = "u2i-pfogKsAmxBVVC2d1lFXKBw",
    price: int = 7200,
    commission: int = 140,
    discount: int = 732,
):
    return {
        "id": order_id,
        "status": status,
        "createdAt": "2026-12-04T19:18:17Z",
        "updatedAt": "2026-12-07T06:08:34Z",
        "delivery": {
            "serviceName": "Авито",
            "serviceType": "pvz",
            "trackingNumber": "5136310965",
        },
        "prices": {
            "price": price,
            "commission": commission,
            "discount": discount,
            "total": price - discount - commission,
        },
        "items": [
            {
                "avitoId": "8178471561",
                "chatId": chat_id,
                "count": 1,
                "title": "Anker Soundcore Liberty 4 Pro черные, ANC",
                "prices": {
                    "price": price,
                    "commission": commission,
                    "discountSum": discount,
                    "total": price - discount - commission,
                },
            }
        ],
    }


async def test_upsert_avito_orders_preserves_crm_status_on_resync(avito_repo, account_id):
    order = make_avito_order(status="delivered")
    await avito_repo.upsert_avito_orders(account_id, [order])

    saved = await avito_repo.get_avito_order(account_id, "55000000215676323")
    assert saved is not None
    assert saved["status"] == "delivered"
    assert saved["crm_status"] == "pending"
    assert saved["total_price_kop"] == 720000
    assert saved["api_commission_kop"] == 14000
    assert saved["buyer_name"] is None

    # Помечаем заказ обработанным (игнорированным) и синкаем повторно с новым статусом
    await avito_repo.set_avito_order_crm_status(account_id, "55000000215676323", "ignored")
    await avito_repo.upsert_avito_orders(account_id, [make_avito_order(status="closed")])

    updated = await avito_repo.get_avito_order(account_id, "55000000215676323")
    assert updated["status"] == "closed"
    assert updated["crm_status"] == "ignored"


async def test_pending_chats_without_buyer_lifecycle(avito_repo, account_id):
    await avito_repo.upsert_avito_orders(account_id, [make_avito_order()])

    missing = await avito_repo.get_pending_order_chats_without_buyer(account_id)
    assert missing == ["u2i-pfogKsAmxBVVC2d1lFXKBw"]

    await avito_repo.update_avito_order_buyer(
        account_id, "u2i-pfogKsAmxBVVC2d1lFXKBw", 777111, "Дмитрий"
    )

    assert await avito_repo.get_pending_order_chats_without_buyer(account_id) == []
    saved = await avito_repo.get_avito_order(account_id, "55000000215676323")
    assert saved["buyer_avito_id"] == 777111
    assert saved["buyer_name"] == "Дмитрий"


async def test_sync_orders_handles_silent_404_and_known_buyer(
    monkeypatch, avito_repo, account_id
):
    fernet_key = Fernet.generate_key().decode()
    cipher = SecretCipher(fernet_key)
    account = {
        "id": account_id,
        "avito_client_id": "cid_1",
        "avito_client_secret_enc": cipher.encrypt("raw_secret"),
        "avito_user_id": 999001,
    }
    cfg = SimpleNamespace(avito_fernet_key=fernet_key)

    mock_orders = [
        make_avito_order(order_id="1001", chat_id="u2i-silent"),
        make_avito_order(order_id="1002", chat_id="u2i-active"),
    ]

    class FakeAvitoClient:
        def __init__(self, client_id, client_secret, user_id):
            assert client_secret == "raw_secret"
            self.closed = False

        async def get_orders(self, limit=20, page=1):
            return mock_orders

        async def get_all_orders(self, days=30, limit=20, max_pages=20):
            return mock_orders

        async def get_chat(self, chat_id: str):
            if chat_id == "u2i-silent":
                raise AvitoAPIError(404, "")
            return {
                "id": chat_id,
                "users": [
                    {"id": 999001, "name": "Магазин"},
                    {"id": 222333, "name": "Алексей"},
                ],
            }

        async def close(self):
            self.closed = True

    monkeypatch.setattr(ao_module, "AvitoClient", FakeAvitoClient)

    synced_count = await ao_module._sync_orders_from_api(account, avito_repo, cfg)
    assert synced_count == 2

    silent = await avito_repo.get_avito_order(account_id, "1001")
    active = await avito_repo.get_avito_order(account_id, "1002")

    assert silent["buyer_name"] is None
    assert active["buyer_name"] == "Алексей"
    assert active["buyer_avito_id"] == 222333


async def test_avito_client_get_all_orders_pagination(monkeypatch):
    client = AvitoClient("cid", "csec", 999001)
    mock_request = AsyncMock(
        side_effect=[
            {"orders": [{"id": "1"}, {"id": "2"}], "hasMore": True},
            {"orders": [{"id": "3"}], "hasMore": False},
        ]
    )
    monkeypatch.setattr(client, "_request", mock_request)

    result = await client.get_all_orders(days=30, limit=2)

    assert [o["id"] for o in result] == ["1", "2", "3"]
    assert mock_request.call_count == 2
    first_path = mock_request.call_args_list[0].args[1]
    second_path = mock_request.call_args_list[1].args[1]
    assert "page=1" in first_path and "dateFrom=" in first_path
    assert "page=2" in second_path