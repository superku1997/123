"""全局配置：优先读环境变量，其次读同目录 .env。"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# 容器默认跑 UTC，报告和任务时间会比本地少 8 小时。
# 统一在这里按东八区生成，避免依赖宿主机/容器的系统时区配置。
CST = timezone(timedelta(hours=8))


def now_str():
    """东八区当前时间，格式 yyyy-MM-dd HH:mm:ss。"""
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def _load_env_file():
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_file()


class Config:
    host = os.getenv("GATE_HOST", "127.0.0.1")
    port = int(os.getenv("GATE_PORT", "9400"))

    # 大模型（OpenAI 兼容协议，默认 DeepSeek）
    llm_api_key = os.getenv("LLM_API_KEY", "")
    llm_base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
    llm_model = os.getenv("LLM_MODEL", "deepseek-chat")
    llm_timeout = int(os.getenv("LLM_TIMEOUT", "120"))
    # 推理型模型（如 deepseek-flash）会先输出思考过程，再给正文；
    # 上限太小会出现「内容为空」——思考把额度用完了。默认给足。
    llm_max_tokens = int(os.getenv("LLM_MAX_TOKENS", "8000"))
    llm_mock = os.getenv("LLM_MOCK", "0") == "1"

    # 引擎：api = 走 HTTP 接口；cli = 调用本机 Claude Code 命令行
    llm_provider = os.getenv("LLM_PROVIDER", "api").strip().lower()
    claude_cmd = os.getenv("CLAUDE_CMD", "")
    claude_timeout = int(os.getenv("CLAUDE_TIMEOUT", "300"))

    # Webhook 签名密钥，留空则不校验（本地模拟触发时用）
    webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")

    # 手动/CI 触发接口的令牌：留空则不校验（仅限本机）；公网部署务必设置
    api_token = os.getenv("API_TOKEN", "")

    # 私有仓库 + Deploy Key：把这些域名的 https clone 地址自动改写成 SSH
    # （GitHub 的 push 报文里给的是 https 地址，不改写会要求输入账号密码）
    git_ssh_hosts = {
        item.strip().lower()
        for item in os.getenv("GIT_SSH_HOSTS", "").split(",")
        if item.strip()
    }

    # 放行策略
    risk_block_levels = {
        item.strip().lower()
        for item in os.getenv("RISK_BLOCK_LEVELS", "high").split(",")
        if item.strip()
    }
    min_pass_rate = float(os.getenv("MIN_PASS_RATE", "0.8"))
    max_diff_chars = int(os.getenv("MAX_DIFF_CHARS", "60000"))
    max_ai_cases = int(os.getenv("MAX_AI_CASES", "10"))

    workspace_dir = Path(os.getenv("GATE_WORKSPACE", BASE_DIR / "workspaces"))
    cases_dir = Path(os.getenv("CASES_DIR", BASE_DIR / "cases"))
    report_dir = Path(os.getenv("REPORT_DIR", BASE_DIR / "reports"))


CONFIG = Config()
for _dir in (CONFIG.workspace_dir, CONFIG.report_dir):
    _dir.mkdir(parents=True, exist_ok=True)
