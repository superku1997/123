"""
Jeepay 轻量压测：只压查询接口 /api/pay/query（纯本地查库，不依赖支付宝）

运行：
  locust -f scripts/perf/locustfile.py --headless -u 20 -r 5 -t 30s \
         --host http://127.0.0.1:9217 --only-summary

参数说明：
  -u 并发用户数   -r 每秒启动用户数   -t 持续时间
  --only-summary 只打印汇总，不刷过程

前置：先执行 seed.sql 造 10 万条 PFT 开头的订单。
"""
import hashlib
import random
import time

from locust import HttpUser, between, task

MCH_NO = "M1796954881"
APP_ID = "6b1b5b02bd89f79beb013fa3"
APP_SECRET = (
    "YP2D5XiNi7stFdluzKITgcwOrDB1QvSZJ8xKMoMfOA0aF0BqAUVQbfWmY0RZIEw4Xh0"
    "vmrtsdWTzKHtz4HEDfatOt9a12UZMlKWWb9S78yoa0t3uJGDZGW04VVNwXbeI"
)
TOTAL_ORDERS = 100000  # 与 seed.sql 生成的数量保持一致


def build_sign(params: dict) -> str:
    """Jeepay MD5 签名：非空参数按 key 字典序拼接 + &key=密钥，MD5 后转大写。"""
    items = sorted(
        (k, v) for k, v in params.items() if v not in (None, "") and k != "sign"
    )
    raw = "&".join(f"{k}={v}" for k, v in items) + f"&key={APP_SECRET}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest().upper()


class QueryUser(HttpUser):
    # 每个请求之间几乎不停顿，尽量压满
    wait_time = between(0.01, 0.05)

    @task
    def query_order(self):
        n = random.randint(1, TOTAL_ORDERS)
        params = {
            "mchNo": MCH_NO,
            "appId": APP_ID,
            "payOrderId": "PFT" + str(n).zfill(15),
            "signType": "MD5",
            "version": "1.0",
            "reqTime": str(int(time.time() * 1000)),
        }
        params["sign"] = build_sign(params)

        with self.client.post(
            "/api/pay/query", data=params, catch_response=True, name="/api/pay/query"
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            body = resp.text.replace(" ", "")
            if '"code":0' not in body:
                resp.failure(f"业务失败: {resp.text[:120]}")
