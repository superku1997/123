"""示例业务代码：支付订单服务（用于演示 AI 审查闸门，非生产代码）。"""
import sqlite3
from decimal import Decimal

from errors import BizError
from config import CHANNEL_MAX_AMOUNT, CHANNEL_SECRET

ORDER_WAITING = 1
ORDER_SUCCESS = 2
ORDER_REFUNDED = 5


class OrderService:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:
        amount = Decimal(str(amount))
        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:
            raise BizError("金额非法")
        if self._exists(mch_no, mch_order_no):
            raise BizError("商户订单已存在")
        cursor = self.conn.execute(
            "insert into t_order(mch_no, mch_order_no, amount, state, refunded, refund_state)"
            " values (?, ?, ?, 0, 0, 0)",
            (mch_no, mch_order_no, str(amount)),
        )
        self.conn.commit()
        return cursor.lastrowid

    def _exists(self, mch_no: str, mch_order_no: str) -> bool:
        cursor = self.conn.execute(
            "select 1 from t_order where mch_no = ? and mch_order_no = ?",
            (mch_no, mch_order_no),
        )
        return cursor.fetchone() is not None

    def get_order(self, order_id: int, mch_no: str):
        """对外查询必须带商户号，防止越权访问。"""
        return self._load(order_id, mch_no)

    def _load(self, order_id: int, mch_no=None):
        sql = "select id, mch_no, amount, state, refunded from t_order where id = ?"
        params = [order_id]
        if mch_no is not None:
            sql += " and mch_no = ?"
            params.append(mch_no)
        row = self.conn.execute(sql, params).fetchone()
        if row is None:
            return None
        return {"id": row[0], "mch_no": row[1], "amount": Decimal(row[2]), "state": row[3], "refunded": Decimal(row[4])}

    def pay_notify(self, order_id: int, channel_amount, sign: str) -> str:
        order = self._load(order_id)
        if order is None:
            raise BizError("订单不存在")
        if sign != self._sign(order):
            raise BizError("验签失败")
        if Decimal(str(channel_amount)) != order["amount"]:
            raise BizError("金额不符")
        if order["state"] == ORDER_SUCCESS:
            return "success"
        if order["state"] != ORDER_WAITING:
            raise BizError("订单状态不允许支付")
        self.conn.execute(
            "update t_order set state = ? where id = ? and state = ?",
            (ORDER_SUCCESS, order_id, ORDER_WAITING),
        )
        self.conn.commit()
        self._notify_merchant(order, "PAY_SUCCESS")
        return "success"

    def refund(self, order_id: int, refund_no: str, refund_amount) -> bool:
        order = self._load(order_id)
        if order is None:
            raise BizError("订单不存在")
        if order["state"] != ORDER_SUCCESS:
            raise BizError("订单状态不允许退款")
        if self._refund_done(refund_no):
            return True
        refund_amount = Decimal(str(refund_amount))
        if refund_amount <= 0:
            raise BizError("退款金额非法")
        if order["refunded"] + refund_amount > order["amount"]:
            raise BizError("退款金额超出可退金额")
        refunded = order["refunded"] + refund_amount
        state = ORDER_REFUNDED if refunded == order["amount"] else ORDER_SUCCESS
        self.conn.execute(
            "update t_order set refunded = ?, refund_state = 1, state = ? where id = ?",
            (str(refunded), state, order_id),
        )
        self.conn.commit()
        self._notify_merchant(order, "REFUND_SUCCESS")
        return True

    def _refund_done(self, refund_no: str) -> bool:
        cursor = self.conn.execute("select 1 from t_refund where refund_no = ?", (refund_no,))
        return cursor.fetchone() is not None

    def _notify_merchant(self, order, event: str) -> None:
        """落通知记录后由重试任务投递，异常向上抛，绝不吞掉。"""
        self.conn.execute(
            "insert into t_notify(order_id, event, state) values (?, ?, 0)",
            (order["id"], event),
        )
        self.conn.commit()

    def _sign(self, order) -> str:
        return f"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:8]}"
