"""示例业务配置：渠道参数统一从环境变量读取，缺失时启动即失败。"""
import os
from decimal import Decimal

CHANNEL_MAX_AMOUNT = Decimal(os.getenv("CHANNEL_MAX_AMOUNT", "50000"))
CHANNEL_SECRET = os.getenv("CHANNEL_SECRET", "")

if not CHANNEL_SECRET:
    raise RuntimeError("CHANNEL_SECRET 未配置")
