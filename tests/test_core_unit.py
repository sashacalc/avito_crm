from cryptography.fernet import Fernet

from bot_accounting.handlers.avito_orders import _extract_buyer_from_chat
from core.crypto import SecretCipher
from core.services.inventory_service import norm_text
from core.services.sales_service import _allocate_commission


def test_secret_cipher_fernet_roundtrip():
    key = Fernet.generate_key().decode()
    cipher = SecretCipher(key)

    encrypted = cipher.encrypt("super_secret_token")
    assert encrypted is not None
    assert encrypted != "super_secret_token"
    assert cipher.decrypt(encrypted) == "super_secret_token"
    assert cipher.encrypt(None) is None
    assert cipher.decrypt(None) is None


def test_secret_cipher_without_key_passthrough():
    cipher = SecretCipher(None)
    assert cipher.decrypt(cipher.encrypt("plain_secret")) == "plain_secret"


def test_allocate_commission_single_item():
    assert _allocate_commission([720000], 14000) == [14000]


def test_allocate_commission_proportional():
    assert _allocate_commission([10000, 30000], 400) == [100, 300]


def test_allocate_commission_preserves_kopeks_on_rounding():
    allocated = _allocate_commission([10000, 10000, 10000], 100)
    assert len(allocated) == 3
    assert sum(allocated) == 100
    assert max(allocated) - min(allocated) <= 1


def test_allocate_commission_zero():
    assert _allocate_commission([10000, 20000], 0) == [0, 0]


def test_norm_text_normalizes_case_and_spaces():
    assert norm_text("  Anker   Liberty 4 Pro ") == norm_text("anker liberty 4 pro")


def test_extract_buyer_from_chat_ignores_owner():
    chat = {
        "id": "u2i-test",
        "users": [
            {"id": 999001, "name": "Продавец"},
            {"id": 555777, "name": "Иван"},
        ],
    }
    buyer_id, buyer_name = _extract_buyer_from_chat(chat, owner_user_id=999001)
    assert buyer_id == 555777
    assert buyer_name == "Иван"


def test_extract_buyer_from_chat_empty_users():
    buyer_id, buyer_name = _extract_buyer_from_chat({"users": []}, owner_user_id=999001)
    assert buyer_id is None
    assert buyer_name is None