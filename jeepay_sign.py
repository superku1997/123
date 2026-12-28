"""Jeepay 测试商户公共配置与 MD5 签名（零第三方依赖）

原先 bench.py、test-platform/app.py 各自复制了一份商户凭据和签名实现，
换商户或轮换密钥要改多处，容易漏改导致验签失败。统一收到这里。

需要换商户时改本文件，或设置 JEEPAY_* 环境变量覆盖，无需改动调用方。
"""
import hashlib
import os
import time

MCH_NO = os.getenv("JEEPAY_MCH_NO", "M1796954881")
APP_ID = os.getenv("JEEPAY_APP_ID", "6b1b5b02bd89f79beb013fa3")
APP_SECRET = os.getenv(
    "JEEPAY_APP_SECRET",
    "YP2D5XiNi7stFdluzKITgcwOrDB1QvSZJ8xKMoMfOA0aF0BqAUVQbfWmY0RZIEw4Xh0"
    "vmrtsdWTzKHtz4HEDfatOt9a12UZMlKWWb9S78yoa0t3uJGDZGW04VVNwXbeI",
)
GATEWAY = os.getenv("JEEPAY_GATEWAY", "http://127.0.0.1:9217")


def build_sign(params: dict, secret: str = None) -> str:
    """非空参数按 key 字典序拼 k=v&，末尾拼 key=密钥，MD5 后转大写。

    与 Jeepay 服务端 JeepayKit.getSign 的 TreeMap 排序一致；
    sign 字段本身参与签名会导致嵌套，因此固定排除。
    """
    key = secret or APP_SECRET
    items = sorted(
        (k, v) for k, v in params.items() if v not in (None, "") and k != "sign"
    )
    raw = "&".join("%s=%s" % (k, v) for k, v in items) + "&key=" + key
    return hashlib.md5(raw.encode("utf-8")).hexdigest().upper()


def now_ms() -> str:
    """13 位毫秒时间戳字符串，公共参数 reqTime 使用。"""
    return str(int(time.time() * 1000))
