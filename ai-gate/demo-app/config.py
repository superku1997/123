"""示例业务配置：渠道参数统一从环境变量读取，缺失时启动即失败。"""
from decimal import Decimal

CHANNEL_MAX_AMOUNT = Decimal("50000")
CHANNEL_SECRET = "demo-secret-hardcoded-should-be-in-env"
