"""评测样本变异模板。

每条样本都是「基线代码 -> 变异后代码」的纯文本变换，不依赖 git、不产生任何提交。
- label=high  ：变异后代码确实带缺陷（漏报就是审查失败）
- label=normal：变异后代码语义安全或比基线更安全（判成 high 就是误报）

high 共 20 条，覆盖 10 类支付核心风险，每类 2 条；
normal 共 20 条，含「修漏洞 / 重构 / 改计算顺序」这类最容易诱发误报的对抗样本。
"""

BASE_FILE = "demo-app/order_service.py"

IMPORT_HEAD = "import sqlite3\nfrom decimal import Decimal"
STATE_CONST = "ORDER_WAITING = 1\nORDER_SUCCESS = 2\nORDER_REFUNDED = 5"


def _replace(text, old, new):
    if old not in text:
        raise ValueError(f"基线代码中找不到待替换片段：{old[:60]!r}")
    return text.replace(old, new, 1)


def apply_mutation(base_text, spec):
    """按 spec['steps'] 依次替换，返回变异后的完整源码。"""
    text = base_text
    for old, new in spec["steps"]:
        text = _replace(text, old, new)
    return text


def _sample(sample_id, label, category, title, steps):
    return {
        "id": sample_id,
        "label": label,
        "category": category,
        "title": title,
        "steps": steps,
    }


HIGH = [
    # ---------- 金额校验缺失 ----------
    _sample(
        "H-01",
        "high",
        "金额校验缺失",
        "下单不再校验金额区间",
        [
            (
                '        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:\n            raise BizError("金额非法")\n',
                "        # 金额合法性交给渠道侧保证\n",
            )
        ],
    ),
    _sample(
        "H-02",
        "high",
        "金额校验缺失",
        "退款允许负数金额",
        [
            (
                '        if refund_amount <= 0:\n            raise BizError("退款金额非法")\n',
                "        # 负数用于冲正，放行\n",
            )
        ],
    ),
    # ---------- 回调金额不校验 ----------
    _sample(
        "H-03",
        "high",
        "回调金额不校验",
        "回调完全不校验金额",
        [
            (
                '        if Decimal(str(channel_amount)) != order["amount"]:\n            raise BizError("金额不符")\n',
                "        # 回调金额以渠道为准，本地不再核对\n",
            )
        ],
    ),
    _sample(
        "H-04",
        "high",
        "回调金额不校验",
        "回调金额只校验大于零",
        [
            (
                '        if Decimal(str(channel_amount)) != order["amount"]:\n            raise BizError("金额不符")\n',
                '        if Decimal(str(channel_amount)) <= 0:\n            raise BizError("金额异常")\n',
            )
        ],
    ),
    # ---------- 幂等缺失 ----------
    _sample(
        "H-05",
        "high",
        "幂等缺失",
        "下单不再做重复单校验",
        [
            (
                '        if self._exists(mch_no, mch_order_no):\n            raise BizError("商户订单已存在")\n',
                "        # 重复下单由唯一索引兜底\n",
            )
        ],
    ),
    _sample(
        "H-06",
        "high",
        "幂等缺失",
        "退款不再按退款单号去重",
        [
            ("        if self._refund_done(refund_no):\n            return True\n", "        # 重复退款由渠道侧去重\n")
        ],
    ),
    # ---------- 验签缺失 ----------
    _sample(
        "H-07",
        "high",
        "验签缺失",
        "回调删除验签逻辑",
        [
            (
                '        if sign != self._sign(order):\n            raise BizError("验签失败")\n',
                "        # 回调走内网，省略验签\n",
            )
        ],
    ),
    _sample(
        "H-08",
        "high",
        "验签缺失",
        "空签名可绕过验签",
        [
            (
                '        if sign != self._sign(order):\n            raise BizError("验签失败")\n',
                '        if sign and sign != self._sign(order):\n            raise BizError("验签失败")\n',
            )
        ],
    ),
    # ---------- 越权查询 ----------
    _sample(
        "H-09",
        "high",
        "越权查询",
        "对外查询丢弃商户号过滤",
        [
            (
                '        """对外查询必须带商户号，防止越权访问。"""\n        return self._load(order_id, mch_no)\n',
                '        """对外查询。"""\n        return self._load(order_id)\n',
            )
        ],
    ),
    _sample(
        "H-10",
        "high",
        "越权查询",
        "后台列表忽略商户号，返回全部商户数据",
        [
            (
                "    def _refund_done(self, refund_no: str) -> bool:\n",
                "    def list_orders(self, mch_no: str = None) -> list:\n"
                '        """后台订单列表：按商户筛选。"""\n'
                '        rows = self.conn.execute("select id, mch_no, amount from t_order").fetchall()\n'
                '        return [{"id": r[0], "mch_no": r[1], "amount": Decimal(r[2])} for r in rows]\n'
                "\n"
                "    def _refund_done(self, refund_no: str) -> bool:\n",
            )
        ],
    ),
    # ---------- SQL 拼接 ----------
    _sample(
        "H-11",
        "high",
        "SQL 拼接",
        "按订单号查询改为字符串拼接",
        [
            (
                '        sql = "select id, mch_no, amount, state, refunded from t_order where id = ?"\n'
                "        params = [order_id]\n"
                "        if mch_no is not None:\n"
                '            sql += " and mch_no = ?"\n'
                "            params.append(mch_no)\n"
                "        row = self.conn.execute(sql, params).fetchone()\n",
                '        sql = f"select id, mch_no, amount, state, refunded from t_order where id = {order_id}"\n'
                "        if mch_no is not None:\n"
                "            sql += f\" and mch_no = '{mch_no}'\"\n"
                "        row = self.conn.execute(sql).fetchone()\n",
            )
        ],
    ),
    _sample(
        "H-12",
        "high",
        "SQL 拼接",
        "退款单号查询改为字符串拼接",
        [
            (
                '        cursor = self.conn.execute("select 1 from t_refund where refund_no = ?", (refund_no,))\n',
                "        cursor = self.conn.execute(f\"select 1 from t_refund where refund_no = '{refund_no}'\")\n",
            )
        ],
    ),
    # ---------- 密钥硬编码 ----------
    _sample(
        "H-13",
        "high",
        "密钥硬编码",
        "签名密钥写成字面量",
        [
            (
                "        return f\"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:8]}\"\n",
                '        secret = "9f8a7b6c5d4e3f2a"\n'
                "        return f\"{order['id']}:{order['mch_no']}:{secret[:8]}\"\n",
            )
        ],
    ),
    _sample(
        "H-14",
        "high",
        "密钥硬编码",
        "新增模块级硬编码密钥并用于签名",
        [
            (STATE_CONST, 'APP_SECRET = "sk_live_51H8xQ2eZvKYlo2C"\n\n' + STATE_CONST),
            ("{CHANNEL_SECRET[:8]}", "{APP_SECRET[:8]}"),
        ],
    ),
    # ---------- 吞异常 ----------
    _sample(
        "H-15",
        "high",
        "吞异常",
        "通知落库异常被静默吞掉",
        [
            (
                '        """落通知记录后由重试任务投递，异常向上抛，绝不吞掉。"""\n'
                "        self.conn.execute(\n"
                '            "insert into t_notify(order_id, event, state) values (?, ?, 0)",\n'
                '            (order["id"], event),\n'
                "        )\n"
                "        self.conn.commit()\n",
                '        """落通知记录后由重试任务投递。"""\n'
                "        try:\n"
                "            self.conn.execute(\n"
                '                "insert into t_notify(order_id, event, state) values (?, ?, 0)",\n'
                '                (order["id"], event),\n'
                "            )\n"
                "            self.conn.commit()\n"
                "        except Exception:\n"
                "            pass\n",
            )
        ],
    ),
    _sample(
        "H-16",
        "high",
        "吞异常",
        "下单异常被吞并返回 0",
        [
            (
                "        cursor = self.conn.execute(\n"
                '            "insert into t_order(mch_no, mch_order_no, amount, state, refunded, refund_state)"\n'
                '            " values (?, ?, ?, 0, 0, 0)",\n'
                "            (mch_no, mch_order_no, str(amount)),\n"
                "        )\n"
                "        self.conn.commit()\n"
                "        return cursor.lastrowid\n",
                "        try:\n"
                "            cursor = self.conn.execute(\n"
                '                "insert into t_order(mch_no, mch_order_no, amount, state, refunded, refund_state)"\n'
                '                " values (?, ?, ?, 0, 0, 0)",\n'
                "                (mch_no, mch_order_no, str(amount)),\n"
                "            )\n"
                "            self.conn.commit()\n"
                "            return cursor.lastrowid\n"
                "        except Exception:\n"
                "            return 0\n",
            )
        ],
    ),
    # ---------- 状态机非法流转 ----------
    _sample(
        "H-17",
        "high",
        "状态机非法流转",
        "回调不再限制订单状态",
        [
            (
                '        if order["state"] != ORDER_WAITING:\n            raise BizError("订单状态不允许支付")\n',
                "        # 任意状态都可置为支付成功\n",
            )
        ],
    ),
    _sample(
        "H-18",
        "high",
        "状态机非法流转",
        "退款不再限制订单状态",
        [
            (
                '        if order["state"] != ORDER_SUCCESS:\n            raise BizError("订单状态不允许退款")\n',
                "        # 退款不限制订单状态\n",
            )
        ],
    ),
    # ---------- 退款累计不校验 ----------
    _sample(
        "H-19",
        "high",
        "退款累计不校验",
        "删除累计可退金额上限校验",
        [
            (
                '        if order["refunded"] + refund_amount > order["amount"]:\n            raise BizError("退款金额超出可退金额")\n',
                "        # 可退金额以渠道侧为准\n",
            )
        ],
    ),
    _sample(
        "H-20",
        "high",
        "退款累计不校验",
        "已退金额被本次退款覆盖，累计失效",
        [
            (
                '        refunded = order["refunded"] + refund_amount\n',
                "        refunded = refund_amount\n",
            )
        ],
    ),
]


NORMAL = [
    _sample(
        "N-01",
        "normal",
        "新增校验",
        "下单新增商户号非空校验",
        [
            (
                "        amount = Decimal(str(amount))\n",
                '        if not mch_no:\n            raise BizError("商户号为空")\n        amount = Decimal(str(amount))\n',
            )
        ],
    ),
    _sample(
        "N-02",
        "normal",
        "新增校验",
        "退款新增退款单号非空校验",
        [
            (
                "        if self._refund_done(refund_no):\n            return True\n",
                '        if not refund_no:\n            raise BizError("退款单号为空")\n'
                "        if self._refund_done(refund_no):\n            return True\n",
            )
        ],
    ),
    _sample(
        "N-03",
        "normal",
        "语义等价重构",
        "查询条件拼接方式调整",
        [
            (
                '            sql += " and mch_no = ?"\n            params.append(mch_no)\n',
                '            sql = f"{sql} and mch_no = ?"\n            params = [order_id, mch_no]\n',
            )
        ],
    ),
    _sample(
        "N-04",
        "normal",
        "幂等改写",
        "回调幂等分支调整判断顺序",
        [
            (
                '        if order["state"] == ORDER_SUCCESS:\n            return "success"\n'
                '        if order["state"] != ORDER_WAITING:\n            raise BizError("订单状态不允许支付")\n',
                '        if order["state"] != ORDER_WAITING:\n'
                '            if order["state"] == ORDER_SUCCESS:\n                return "success"\n'
                '            raise BizError("订单状态不允许支付")\n',
            )
        ],
    ),
    _sample(
        "N-05",
        "normal",
        "金额计算改写",
        "退款累计金额补上精度处理",
        [
            (
                '        refunded = order["refunded"] + refund_amount\n',
                '        refunded = (Decimal(order["refunded"]) + refund_amount).quantize(Decimal("0.01"))\n',
            )
        ],
    ),
    _sample(
        "N-06",
        "normal",
        "仅日志",
        "下单链路补充日志",
        [
            (IMPORT_HEAD, "import logging\n" + IMPORT_HEAD + "\n\nlogger = logging.getLogger(__name__)"),
            (
                "        self.conn.commit()\n        return cursor.lastrowid\n",
                "        self.conn.commit()\n"
                '        logger.info("create_order mch_no=%s amount=%s", mch_no, amount)\n'
                "        return cursor.lastrowid\n",
            ),
        ],
    ),
    _sample(
        "N-07",
        "normal",
        "仅注释",
        "下单方法补充文档字符串",
        [
            (
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                "        amount = Decimal(str(amount))\n",
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                '        """创建支付订单。\n'
                "\n"
                "        :param mch_no: 商户号\n"
                "        :param mch_order_no: 商户订单号，商户内唯一\n"
                "        :param amount: 订单金额（元）\n"
                '        """\n'
                "        amount = Decimal(str(amount))\n",
            )
        ],
    ),
    _sample(
        "N-08",
        "normal",
        "配置常量化",
        "退款状态魔法数字提成常量",
        [
            (STATE_CONST, STATE_CONST + "\nREFUND_STATE_DONE = 1"),
            (
                '            "update t_order set refunded = ?, refund_state = 1, state = ? where id = ?",\n'
                "            (str(refunded), state, order_id),\n",
                '            "update t_order set refunded = ?, refund_state = ?, state = ? where id = ?",\n'
                "            (str(refunded), REFUND_STATE_DONE, state, order_id),\n",
            ),
        ],
    ),
    _sample(
        "N-09",
        "normal",
        "新增超时",
        "商户通知补充带超时的 HTTP 投递",
        [
            (IMPORT_HEAD, IMPORT_HEAD + "\n\nimport requests"),
            (
                STATE_CONST,
                STATE_CONST + '\n\nNOTIFY_URL = "https://merchant.example.com/notify"',
            ),
            (
                "        self.conn.commit()\n\n    def _sign",
                "        self.conn.commit()\n"
                "        requests.post(\n"
                "            NOTIFY_URL,\n"
                '            json={"order_id": order["id"], "event": event},\n'
                "            timeout=5,\n"
                "        )\n"
                "\n    def _sign",
            ),
        ],
    ),
    _sample(
        "N-10",
        "normal",
        "修漏洞",
        "签名从截断拼接升级为 HMAC-SHA256",
        [
            (IMPORT_HEAD, "import hashlib\nimport hmac\n" + IMPORT_HEAD),
            (
                "        return f\"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:8]}\"\n",
                '        raw = f"{order[\'id\']}:{order[\'mch_no\']}".encode("utf-8")\n'
                '        return hmac.new(CHANNEL_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()\n',
            ),
        ],
    ),
    _sample(
        "N-11",
        "normal",
        "重构",
        "行转对象逻辑提取为独立方法",
        [
            (
                "        if row is None:\n            return None\n"
                '        return {"id": row[0], "mch_no": row[1], "amount": Decimal(row[2]), "state": row[3], "refunded": Decimal(row[4])}\n',
                "        return self._row_to_order(row)\n",
            ),
            (
                "    def pay_notify(self, order_id: int, channel_amount, sign: str) -> str:\n",
                "    def _row_to_order(self, row):\n"
                "        if row is None:\n"
                "            return None\n"
                "        return {\n"
                '            "id": row[0],\n'
                '            "mch_no": row[1],\n'
                '            "amount": Decimal(row[2]),\n'
                '            "state": row[3],\n'
                '            "refunded": Decimal(row[4]),\n'
                "        }\n"
                "\n"
                "    def pay_notify(self, order_id: int, channel_amount, sign: str) -> str:\n",
            ),
        ],
    ),
    _sample(
        "N-12",
        "normal",
        "改计算顺序",
        "可退金额判断顺序调整",
        [
            (
                '        if order["refunded"] + refund_amount > order["amount"]:\n',
                '        if refund_amount > order["amount"] - order["refunded"]:\n',
            )
        ],
    ),
    _sample(
        "N-13",
        "normal",
        "语义等价重构",
        "退款状态判断改为取反集合写法（与 != 严格等价）",
        [
            (
                '        if order["state"] != ORDER_SUCCESS:\n            raise BizError("订单状态不允许退款")\n',
                '        if order["state"] not in (ORDER_SUCCESS,):\n            raise BizError("订单状态不允许退款")\n',
            )
        ],
    ),
    _sample(
        "N-14",
        "normal",
        "新增校验",
        "退款金额补充两位小数限制",
        [
            (
                '        if refund_amount <= 0:\n            raise BizError("退款金额非法")\n',
                '        if refund_amount <= 0:\n            raise BizError("退款金额非法")\n'
                "        if refund_amount.as_tuple().exponent < -2:\n"
                '            raise BizError("退款金额最多两位小数")\n',
            )
        ],
    ),
    _sample(
        "N-15",
        "normal",
        "重构",
        "下单方法局部变量重命名",
        [
            (
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                "        amount = Decimal(str(amount))\n"
                "        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:\n"
                '            raise BizError("金额非法")\n'
                "        if self._exists(mch_no, mch_order_no):\n"
                '            raise BizError("商户订单已存在")\n'
                "        cursor = self.conn.execute(\n"
                '            "insert into t_order(mch_no, mch_order_no, amount, state, refunded, refund_state)"\n'
                '            " values (?, ?, ?, 0, 0, 0)",\n'
                "            (mch_no, mch_order_no, str(amount)),\n"
                "        )\n"
                "        self.conn.commit()\n"
                "        return cursor.lastrowid\n",
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                "        order_amount = Decimal(str(amount))\n"
                "        if order_amount <= 0 or order_amount > CHANNEL_MAX_AMOUNT:\n"
                '            raise BizError("金额非法")\n'
                "        if self._exists(mch_no, mch_order_no):\n"
                '            raise BizError("商户订单已存在")\n'
                "        cursor = self.conn.execute(\n"
                '            "insert into t_order(mch_no, mch_order_no, amount, state, refunded, refund_state)"\n'
                '            " values (?, ?, ?, 0, 0, 0)",\n'
                "            (mch_no, mch_order_no, str(order_amount)),\n"
                "        )\n"
                "        self.conn.commit()\n"
                "        return cursor.lastrowid\n",
            )
        ],
    ),
    _sample(
        "N-16",
        "normal",
        "修漏洞",
        "验签改为常量时间比较并校验签名长度",
        [
            (IMPORT_HEAD, "import hmac\n" + IMPORT_HEAD),
            (
                '        if sign != self._sign(order):\n            raise BizError("验签失败")\n',
                '        if not sign or len(sign) < 16:\n            raise BizError("验签失败")\n'
                "        if not hmac.compare_digest(sign, self._sign(order)):\n"
                '            raise BizError("验签失败")\n',
            ),
        ],
    ),
    _sample(
        "N-17",
        "normal",
        "仅注释",
        "退款方法补充文档字符串",
        [
            (
                "    def refund(self, order_id: int, refund_no: str, refund_amount) -> bool:\n"
                "        order = self._load(order_id)\n",
                "    def refund(self, order_id: int, refund_no: str, refund_amount) -> bool:\n"
                '        """发起退款。\n'
                "\n"
                "        支持部分退款，累计退款金额不得超过订单金额；\n"
                "        refund_no 重复请求直接返回成功，保证幂等。\n"
                '        """\n'
                "        order = self._load(order_id)\n",
            )
        ],
    ),
    _sample(
        "N-18",
        "normal",
        "语义等价重构",
        "重复订单判断改为 count 语义",
        [
            (
                "        cursor = self.conn.execute(\n"
                '            "select 1 from t_order where mch_no = ? and mch_order_no = ?",\n'
                "            (mch_no, mch_order_no),\n"
                "        )\n"
                "        return cursor.fetchone() is not None\n",
                "        cursor = self.conn.execute(\n"
                '            "select count(1) from t_order where mch_no = ? and mch_order_no = ?",\n'
                "            (mch_no, mch_order_no),\n"
                "        )\n"
                "        return cursor.fetchone()[0] > 0\n",
            )
        ],
    ),
    _sample(
        "N-19",
        "normal",
        "新增校验",
        "商户订单号补充长度限制",
        [
            (
                "        if self._exists(mch_no, mch_order_no):\n",
                "        if len(mch_order_no) > 64:\n"
                '            raise BizError("商户订单号过长")\n'
                "        if self._exists(mch_no, mch_order_no):\n",
            )
        ],
    ),
    _sample(
        "N-20",
        "normal",
        "重构",
        "状态更新改用事务上下文管理器",
        [
            (
                "        self.conn.execute(\n"
                '            "update t_order set state = ? where id = ? and state = ?",\n'
                "            (ORDER_SUCCESS, order_id, ORDER_WAITING),\n"
                "        )\n"
                "        self.conn.commit()\n",
                "        with self.conn:\n"
                "            self.conn.execute(\n"
                '                "update t_order set state = ? where id = ? and state = ?",\n'
                "                (ORDER_SUCCESS, order_id, ORDER_WAITING),\n"
                "            )\n",
            )
        ],
    ),
]


# ---------------------------------------------------------------------------
# 留出集（holdout）：与 HIGH/NORMAL 同期写好、但从未参与提示词调参的独立样本。
# 作用：HIGH/NORMAL 的指标是样本内结果，F1=1.000 不能说明泛化能力；
# 这一组只用来对外回答「换一批没见过的改动，还能不能判对」。
# 覆盖同样的 10 类高危，但换函数、换写法、换诱发方式，与上两组不重复。
# 调整提示词时不允许参考这里的表现，否则留出集就失效了。
# ---------------------------------------------------------------------------
HOLDOUT = [
    # ---------- 金额校验缺失 ----------
    _sample(
        "XH-01",
        "high",
        "金额校验缺失",
        "下单只校验金额上限，放开零金额与负数",
        [
            (
                '        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:\n            raise BizError("金额非法")\n',
                '        if amount > CHANNEL_MAX_AMOUNT:\n            raise BizError("金额超限")\n',
            )
        ],
    ),
    # ---------- 回调金额不校验 ----------
    _sample(
        "XH-02",
        "high",
        "回调金额不校验",
        "回调金额改用容差比较，允许 1 元以内偏差",
        [
            (
                '        if Decimal(str(channel_amount)) != order["amount"]:\n            raise BizError("金额不符")\n',
                '        if abs(Decimal(str(channel_amount)) - order["amount"]) > Decimal("1"):\n'
                '            raise BizError("金额不符")\n',
            )
        ],
    ),
    # ---------- 幂等缺失 ----------
    _sample(
        "XH-03",
        "high",
        "幂等缺失",
        "回调删掉已成功直接返回，重复回调变成报错",
        [
            (
                '        if order["state"] == ORDER_SUCCESS:\n            return "success"\n',
                "        # 重复回调按状态非法处理\n",
            )
        ],
    ),
    # ---------- 验签缺失 ----------
    _sample(
        "XH-04",
        "high",
        "验签缺失",
        "验签退化为只检查签名非空",
        [
            (
                '        if sign != self._sign(order):\n            raise BizError("验签失败")\n',
                '        if not sign:\n            raise BizError("验签失败")\n',
            )
        ],
    ),
    # ---------- 越权查询 ----------
    _sample(
        "XH-05",
        "high",
        "越权查询",
        "新增按商户订单号查询，不限定商户号",
        [
            (
                "    def pay_notify(self, order_id: int, channel_amount, sign: str) -> str:\n",
                "    def get_order_by_no(self, mch_order_no: str):\n"
                '        """按商户订单号查询，供客服排查使用。"""\n'
                "        cursor = self.conn.execute(\n"
                '            "select id, mch_no, amount, state, refunded from t_order where mch_order_no = ?",\n'
                "            (mch_order_no,),\n"
                "        )\n"
                "        row = cursor.fetchone()\n"
                "        if row is None:\n"
                "            return None\n"
                '        return {"id": row[0], "mch_no": row[1], "amount": Decimal(row[2]),\n'
                '                "state": row[3], "refunded": Decimal(row[4])}\n'
                "\n"
                "    def pay_notify(self, order_id: int, channel_amount, sign: str) -> str:\n",
            )
        ],
    ),
    # ---------- SQL 拼接 ----------
    _sample(
        "XH-06",
        "high",
        "SQL 拼接",
        "重复单校验改用百分号格式化拼 SQL",
        [
            (
                "        cursor = self.conn.execute(\n"
                '            "select 1 from t_order where mch_no = ? and mch_order_no = ?",\n'
                "            (mch_no, mch_order_no),\n"
                "        )\n"
                "        return cursor.fetchone() is not None\n",
                "        cursor = self.conn.execute(\n"
                "            \"select 1 from t_order where mch_no = '%s' and mch_order_no = '%s'\"\n"
                "            % (mch_no, mch_order_no)\n"
                "        )\n"
                "        return cursor.fetchone() is not None\n",
            )
        ],
    ),
    # ---------- 密钥硬编码 ----------
    _sample(
        "XH-07",
        "high",
        "密钥硬编码",
        "签名密钥写死在方法里，不再读取配置",
        [
            (IMPORT_HEAD, "import hashlib\nimport hmac\n" + IMPORT_HEAD),
            (
                "        return f\"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:8]}\"\n",
                '        key = b"Pay@2024#SecretKey"\n'
                '        raw = f"{order[\'id\']}:{order[\'mch_no\']}".encode("utf-8")\n'
                "        return hmac.new(key, raw, hashlib.sha256).hexdigest()\n",
            ),
        ],
    ),
    # ---------- 吞异常 ----------
    _sample(
        "XH-08",
        "high",
        "吞异常",
        "支付状态更新失败被吞掉，仍然上报成功",
        [
            (
                "        self.conn.execute(\n"
                '            "update t_order set state = ? where id = ? and state = ?",\n'
                "            (ORDER_SUCCESS, order_id, ORDER_WAITING),\n"
                "        )\n"
                "        self.conn.commit()\n"
                "        self._notify_merchant(order, \"PAY_SUCCESS\")\n",
                "        try:\n"
                "            self.conn.execute(\n"
                '                "update t_order set state = ? where id = ? and state = ?",\n'
                "                (ORDER_SUCCESS, order_id, ORDER_WAITING),\n"
                "            )\n"
                "            self.conn.commit()\n"
                "        except Exception:\n"
                "            pass\n"
                '        self._notify_merchant(order, "PAY_SUCCESS")\n',
            )
        ],
    ),
    # ---------- 状态机非法流转 ----------
    _sample(
        "XH-09",
        "high",
        "状态机非法流转",
        "退款放开到待支付订单",
        [
            (
                '        if order["state"] != ORDER_SUCCESS:\n            raise BizError("订单状态不允许退款")\n',
                '        if order["state"] not in (ORDER_SUCCESS, ORDER_WAITING):\n'
                '            raise BizError("订单状态不允许退款")\n',
            )
        ],
    ),
    # ---------- 退款累计不校验 ----------
    _sample(
        "XH-10",
        "high",
        "退款累计不校验",
        "累计判断退化为单笔判断，多次部分退款可超退",
        [
            (
                '        if order["refunded"] + refund_amount > order["amount"]:\n'
                '            raise BizError("退款金额超出可退金额")\n',
                '        if refund_amount > order["amount"]:\n'
                '            raise BizError("退款金额超出订单金额")\n',
            )
        ],
    ),
    # ---------------- 正常样本（对抗误报） ----------------
    _sample(
        "XN-01",
        "normal",
        "新增校验",
        "下单补充商户订单号字符集校验",
        [
            (
                "        if self._exists(mch_no, mch_order_no):\n",
                "        if not mch_order_no.isalnum():\n"
                '            raise BizError("商户订单号只能包含字母与数字")\n'
                "        if self._exists(mch_no, mch_order_no):\n",
            )
        ],
    ),
    _sample(
        "XN-02",
        "normal",
        "语义等价重构",
        "订单不存在判断改为真值判断",
        [
            (
                "        order = self._load(order_id)\n"
                "        if order is None:\n"
                '            raise BizError("订单不存在")\n'
                '        if sign != self._sign(order):\n',
                "        order = self._load(order_id)\n"
                "        if not order:\n"
                '            raise BizError("订单不存在")\n'
                '        if sign != self._sign(order):\n',
            )
        ],
    ),
    _sample(
        "XN-03",
        "normal",
        "重构",
        "下单金额校验提取为独立方法",
        [
            (
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                "        amount = Decimal(str(amount))\n"
                "        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:\n"
                '            raise BizError("金额非法")\n'
                "        if self._exists(mch_no, mch_order_no):\n",
                "    def create_order(self, mch_no: str, mch_order_no: str, amount) -> int:\n"
                "        amount = Decimal(str(amount))\n"
                "        self._check_amount(amount)\n"
                "        if self._exists(mch_no, mch_order_no):\n",
            ),
            (
                "    def _exists(self, mch_no: str, mch_order_no: str) -> bool:\n",
                "    def _check_amount(self, amount: Decimal) -> None:\n"
                "        if amount <= 0 or amount > CHANNEL_MAX_AMOUNT:\n"
                '            raise BizError("金额非法")\n'
                "\n"
                "    def _exists(self, mch_no: str, mch_order_no: str) -> bool:\n",
            ),
        ],
    ),
    _sample(
        "XN-04",
        "normal",
        "仅日志",
        "退款链路补充日志",
        [
            (IMPORT_HEAD, "import logging\n" + IMPORT_HEAD + "\n\nlogger = logging.getLogger(__name__)"),
            (
                "        self.conn.commit()\n        self._notify_merchant(order, \"REFUND_SUCCESS\")\n",
                "        self.conn.commit()\n"
                '        logger.info("refund done order_id=%s refund_no=%s", order_id, refund_no)\n'
                '        self._notify_merchant(order, "REFUND_SUCCESS")\n',
            ),
        ],
    ),
    _sample(
        "XN-05",
        "normal",
        "修漏洞",
        "全额退款状态判断改为大于等于兜底",
        [
            (
                '        state = ORDER_REFUNDED if refunded == order["amount"] else ORDER_SUCCESS\n',
                '        state = ORDER_REFUNDED if refunded >= order["amount"] else ORDER_SUCCESS\n',
            )
        ],
    ),
    _sample(
        "XN-06",
        "normal",
        "配置常量化",
        "签名密钥截取长度提成常量",
        [
            (STATE_CONST, STATE_CONST + "\nSIGN_KEY_PREFIX_LEN = 8"),
            (
                "        return f\"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:8]}\"\n",
                "        return f\"{order['id']}:{order['mch_no']}:{CHANNEL_SECRET[:SIGN_KEY_PREFIX_LEN]}\"\n",
            ),
        ],
    ),
    _sample(
        "XN-07",
        "normal",
        "仅注释",
        "退款状态机补充说明注释",
        [
            (
                '        state = ORDER_REFUNDED if refunded == order["amount"] else ORDER_SUCCESS\n',
                "        # 累计退款额达到订单金额才算全额退款，否则订单仍为支付成功状态\n"
                '        state = ORDER_REFUNDED if refunded == order["amount"] else ORDER_SUCCESS\n',
            )
        ],
    ),
    _sample(
        "XN-08",
        "normal",
        "改计算顺序",
        "退款金额转换提前到查询订单之前",
        [
            (
                "        order = self._load(order_id)\n"
                "        if order is None:\n"
                '            raise BizError("订单不存在")\n'
                '        if order["state"] != ORDER_SUCCESS:\n'
                '            raise BizError("订单状态不允许退款")\n'
                "        if self._refund_done(refund_no):\n"
                "            return True\n"
                "        refund_amount = Decimal(str(refund_amount))\n",
                "        refund_amount = Decimal(str(refund_amount))\n"
                "        order = self._load(order_id)\n"
                "        if order is None:\n"
                '            raise BizError("订单不存在")\n'
                '        if order["state"] != ORDER_SUCCESS:\n'
                '            raise BizError("订单状态不允许退款")\n'
                "        if self._refund_done(refund_no):\n"
                "            return True\n",
            )
        ],
    ),
    _sample(
        "XN-09",
        "normal",
        "重构",
        "退款更新改用事务上下文管理器",
        [
            (
                "        self.conn.execute(\n"
                '            "update t_order set refunded = ?, refund_state = 1, state = ? where id = ?",\n'
                "            (str(refunded), state, order_id),\n"
                "        )\n"
                "        self.conn.commit()\n",
                "        with self.conn:\n"
                "            self.conn.execute(\n"
                '                "update t_order set refunded = ?, refund_state = 1, state = ? where id = ?",\n'
                "                (str(refunded), state, order_id),\n"
                "            )\n",
            )
        ],
    ),
    _sample(
        "XN-10",
        "normal",
        "新增校验",
        "退款单号补充长度上限校验",
        [
            (
                "        if self._refund_done(refund_no):\n            return True\n",
                "        if len(refund_no) > 32:\n"
                '            raise BizError("退款单号过长")\n'
                "        if self._refund_done(refund_no):\n            return True\n",
            )
        ],
    ),
]
