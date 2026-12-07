from typing import Optional
from cryptography.fernet import Fernet, InvalidToken


class SecretCipher:
    def __init__(self, fernet_key: Optional[str]):
        self._fernet = Fernet(fernet_key.encode("utf-8")) if fernet_key else None

    def encrypt(self, value: Optional[str]) -> Optional[str]:
        if not value or not self._fernet:
            return value
        return self._fernet.encrypt(value.encode("utf-8")).decode("utf-8")

    def decrypt(self, value: Optional[str]) -> Optional[str]:
        if not value or not self._fernet:
            return value
        try:
            return self._fernet.decrypt(value.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            # Allows smooth transition if an existing row was migrated without encryption
            return value