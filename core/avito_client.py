import asyncio
import logging
import time
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta, timezone

import aiohttp

log = logging.getLogger("core.avito_client")

BASE_URL = "https://api.avito.ru"


class AvitoAuthError(Exception):
    pass


class AvitoAPIError(Exception):
    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"Avito API HTTP {status}: {body[:300]}")


class AvitoRateLimitError(AvitoAPIError):
    def __init__(self, body: str, retry_after: Optional[int] = None):
        self.retry_after = retry_after
        super().__init__(429, body)


class AvitoClient:
    def __init__(self, client_id: str, client_secret: str, user_id: int):
        self.client_id = client_id
        self.client_secret = client_secret
        self.user_id = int(user_id)
        self._token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._lock = asyncio.Lock()
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _ensure_token(self, force: bool = False) -> str:
        async with self._lock:
            if not force and self._token and time.time() < self._token_expires_at - 300:
                return self._token
            session = await self._get_session()
            async with session.post(
                f"{BASE_URL}/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
            ) as resp:
                if resp.status != 200:
                    raise AvitoAuthError(f"Token error {resp.status}: {await resp.text()}")
                data = await resp.json()
            self._token = data["access_token"]
            self._token_expires_at = time.time() + int(data.get("expires_in", 86400))
            return self._token

    async def _request(self, method: str, path: str, **kwargs) -> Any:
        session = await self._get_session()
        url = f"{BASE_URL}{path}"

        for attempt in range(2):
            token = await self._ensure_token(force=(attempt > 0))
            headers = dict(kwargs.pop("headers", {}))
            headers["Authorization"] = f"Bearer {token}"
            if "json" in kwargs:
                headers.setdefault("Content-Type", "application/json")

            async with session.request(method, url, headers=headers, **kwargs) as resp:
                text = await resp.text()
                if resp.status == 401 and attempt == 0:
                    continue
                if resp.status == 429:
                    ra = resp.headers.get("Retry-After")
                    raise AvitoRateLimitError(text, int(ra) if ra and ra.isdigit() else None)
                if resp.status >= 400:
                    raise AvitoAPIError(resp.status, text)
                return await resp.json() if text else {}
            
    async def get_chat(self, chat_id: str) -> Dict[str, Any]:
        return await self._request(
            "GET",
            f"/messenger/v2/accounts/{self.user_id}/chats/{chat_id}",
        )

    async def get_all_orders(
        self,
        days: int = 30,
        limit: int = 20,
        max_pages: int = 20,
    ) -> List[Dict[str, Any]]:
        date_from = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
        all_orders: List[Dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            resp = await self._request(
                "GET",
                f"/order-management/1/orders?limit={limit}&page={page}&dateFrom={date_from}",
            )
            batch = resp.get("orders") or []
            all_orders.extend(batch)
            if not resp.get("hasMore") or not batch:
                break
        return all_orders

    # ---------- 1. CATALOG ----------
    async def get_all_items(
        self, statuses: str = "active,old,removed,blocked,rejected"
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page, per_page = 1, 50
        while True:
            data = await self._request(
                "GET",
                "/core/v1/items",
                params={"status": statuses, "page": page, "per_page": per_page},
            )
            batch = data.get("resources", [])
            if not batch:
                break
            items.extend(batch)
            if len(batch) < per_page:
                break
            page += 1
            await asyncio.sleep(0.3)
        return items

    # ---------- 2. STATS V2 (PER ITEM, PER DAY, 1 REQ/MIN) ----------
    async def get_items_stats_v2(
        self, date_from: str, date_to: str, grouping: str = "item"
    ) -> List[Dict[str, Any]]:
        body = {
            "dateFrom": date_from,
            "dateTo": date_to,
            "grouping": grouping,
            "limit": 1000,
            "offset": 0,
            "metrics": [
                "impressions",
                "views",
                "contacts",
                "contactsShowPhone",
                "contactsMessenger",
                "favorites",
                "orderedItems",
                "orderedItemsPrice",
                "deliveredItems",
                "deliveredItemsPrice",
                "allSpending",
                "commission",
            ],
        }
        data = await self._request(
            "POST", f"/stats/v2/accounts/{self.user_id}/items", json=body
        )
        return data.get("result", {}).get("groupings", [])

    # ---------- 3. MESSENGER (unread_only=false returns text without Max) ----------
    async def get_chats(
        self, limit: int = 20, chat_types: str = "u2i,u2u"
    ) -> List[Dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/messenger/v2/accounts/{self.user_id}/chats",
            params={
                "limit": limit,
                "offset": 0,
                "unread_only": "false",
                "chat_types": chat_types,
            },
        )
        return data.get("chats", [])

    async def get_chat(self, chat_id: str) -> Dict[str, Any]:
        return await self._request(
            "GET",
            f"/messenger/v2/accounts/{self.user_id}/chats/{chat_id}",
        )

    async def get_chat_messages(self, chat_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/messenger/v3/accounts/{self.user_id}/chats/{chat_id}/messages/",
            params={"limit": limit, "offset": 0},
        )
        return data.get("messages", [])
    

    # ---------- 4. REVIEWS ----------
    async def get_rating_info(self) -> Dict[str, Any]:
        return await self._request("GET", "/ratings/v1/info")

    async def get_reviews(self, offset: int = 0, limit: int = 20) -> List[Dict[str, Any]]:
        data = await self._request(
            "GET", "/ratings/v1/reviews", params={"offset": offset, "limit": limit}
        )
        return data.get("reviews", [])

    async def reply_to_review(self, review_id: int, message: str) -> Dict[str, Any]:
        return await self._request(
            "POST",
            "/ratings/v1/answers",
            json={"reviewId": int(review_id), "message": message.strip()},
        )

    # ---------- 4.1. orders ----------
    async def get_orders(self, limit: int = 20, page: int = 1) -> List[Dict[str, Any]]:
        data = await self._request(
            "GET",
            "/order-management/1/orders",
            params={"limit": limit, "page": page},
        )
        return data.get("orders", [])

    # ---------- 5. CPX PROMO (BID PER VIEW WITH HARD CAPS) ----------
    async def get_cpx_bids(self, item_id: int) -> Dict[str, Any]:
        return await self._request("GET", f"/cpxpromo/1/getBids/{item_id}")

    async def set_cpx_manual_bid(
        self,
        item_id: int,
        bid_kop: int,
        max_bid_kop: int,
        daily_limit_kop: Optional[int] = None,
        action_type_id: int = 5,
    ) -> Dict[str, Any]:
        if bid_kop <= 0 or bid_kop % 100 != 0:
            raise ValueError("CPX bid must be a positive multiple of 1 RUB (100 kopecks).")
        if bid_kop > max_bid_kop:
            raise ValueError(
                f"Bid {bid_kop / 100:.2f} RUB exceeds hard cap {max_bid_kop / 100:.2f} RUB."
            )
        payload: Dict[str, Any] = {
            "actionTypeID": int(action_type_id),
            "bidPenny": int(bid_kop),
            "itemID": int(item_id),
        }
        if daily_limit_kop is not None:
            if daily_limit_kop <= 0 or daily_limit_kop % 100 != 0:
                raise ValueError("Daily limit must be a positive multiple of 1 RUB.")
            payload["limitPenny"] = int(daily_limit_kop)

        return await self._request("POST", "/cpxpromo/1/setManual", json=payload)

    async def remove_cpx_promo(self, item_id: int) -> Dict[str, Any]:
        return await self._request("POST", "/cpxpromo/1/remove", json={"itemID": int(item_id)})

    # ---------- 6. STOCK MANAGEMENT (snake_case verified) ----------
    async def get_stock_info(
        self, item_ids: List[int], strong_consistency: bool = True
    ) -> Dict[int, Dict[str, Any]]:
        out: Dict[int, Dict[str, Any]] = {}
        for i in range(0, len(item_ids), 10):
            chunk = item_ids[i : i + 10]
            data = await self._request(
                "POST",
                "/stock-management/1/info",
                json={"item_ids": chunk, "strong_consistency": strong_consistency},
            )
            for row in data.get("stocks", []):
                iid = row.get("item_id", row.get("itemId"))
                if iid is None:
                    continue
                out[int(iid)] = {
                    "quantity": row.get("quantity"),
                    "is_out_of_stock": row.get("is_out_of_stock", row.get("isOutOfStock", False)),
                    "is_unlimited": row.get("is_unlimited", row.get("isUnlimited", False)),
                    "is_multiple": row.get("is_multiple", row.get("isMultiple", False)),
                }
        return out

    async def update_stock(self, item_quantities: Dict[int, int]) -> Dict[int, Dict[str, Any]]:
        stocks = [{"item_id": int(iid), "quantity": int(qty)} for iid, qty in item_quantities.items()]
        data = await self._request("PUT", "/stock-management/1/stocks", json={"stocks": stocks[:200]})
        out: Dict[int, Dict[str, Any]] = {}
        for row in data.get("stocks", []):
            iid = row.get("item_id", row.get("itemId"))
            if iid is None:
                continue
            errs = row.get("errors") or []
            out[int(iid)] = {
                "success": bool(row.get("success", False)),
                "error": "; ".join(str(e) for e in errs) if errs else None,
            }
        return out