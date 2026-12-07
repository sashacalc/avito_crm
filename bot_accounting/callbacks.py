from aiogram.filters.callback_data import CallbackData

class AoCb(CallbackData, prefix="ao"):
    a: str          # list | sync | view | imp | pick_prod | ignore
    v: str = ""

    
class NavCb(CallbackData, prefix="nav"):
    a: str          # home


class SellCb(CallbackData, prefix="s"):
    a: str          # start | prod | cart_add | cart_done | chat | manual_buyer | deliv | cancel
    v: str = ""


class InvCb(CallbackData, prefix="inv"):
    a: str          # home | list | dead | turn | check
    v: int = 0


class AnCb(CallbackData, prefix="an"):
    a: str          # pnl | sku_cac | ltv
    days: int = 30


class PoCb(CallbackData, prefix="po"):
    a: str          # menu | item | recv_full | recv_part | cancel_item | new | sel | new_sel | prod | new_prod | cart_add | cart_save | edits | edit_sup | stats
    v: int = 0


class HistCb(CallbackData, prefix="h"):
    a: str          # list | view | chat | edit_p | can_pick | can_do
    v: int = 0      # order_id or item_id
    p: int = 0      # page or reason code


class SetCb(CallbackData, prefix="st"):
    a: str          # menu | toggle | add_mgr | del_mgr
    v: str = ""


class ExpCb(CallbackData, prefix="ex"):
    a: str          # xlsx
