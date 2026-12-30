"""上线前自检：把「服务真能被 GitHub 调用、能真正挡住合并」拆成可执行的检查项。

只读，不改任何远端配置。缺什么会明确列出来，避免上线后才发现门禁是空转的。

检查顺序：
1. 本地配置：模型密钥、GitHub token、webhook 密钥、API token、公网地址
2. 服务可达：GET {PUBLIC_BASE_URL}/health 返回 200 且 llm_ready / webhook_verify 为真
3. webhook 已注册：仓库 hooks 里有指向 {PUBLIC_BASE_URL}/webhook/github 的条目且订阅了 pull_request
4. 检查项已上报：目标分支最新提交上出现过 CHECK_RUN_NAME（没出现过就配分支保护会卡死 PR）
5. 分支保护：必需检查里是否已包含 CHECK_RUN_NAME（提示下一步该跑 setup_branch_protection.py）

用法：
    python scripts/preflight_deploy.py
    python scripts/preflight_deploy.py --repo owner/repo --branch main --base-url https://gate.example.com
"""
import argparse
import json
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from setup_branch_protection import DEFAULT_CHECK_NAME, DEFAULT_API_URL, call, default_setting, detect_repo  # noqa: E402

RESULTS = []


def _loads(text, default):
    """call() 返回的是格式化过的 JSON 文本，解析失败时退回默认值，不让自检本身崩掉。"""
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def record(level, name, detail=""):
    RESULTS.append(level)
    print(f"  [{level}] {name}{('：' + detail) if detail else ''}")


def check_local_config():
    from config import CONFIG  # 延迟导入：让它先读到 .env

    print("\n一、本地配置")
    items = [
        ("模型密钥 LLM_API_KEY", bool(CONFIG.llm_api_key) or CONFIG.llm_mock, "留空则无法真实审查"),
        ("GitHub token GITHUB_TOKEN", bool(CONFIG.github_token), "留空则不会回写 Check Run，门禁挡不住合并"),
        ("Webhook 密钥 GITHUB_WEBHOOK_SECRET", bool(CONFIG.webhook_secret), "留空会直接拒绝所有 webhook"),
        ("接口令牌 API_TOKEN", bool(CONFIG.api_token), "公网部署必须设置，否则谁都能触发审查"),
        ("公网地址 PUBLIC_BASE_URL", "127.0.0.1" not in CONFIG.public_base_url and "localhost" not in CONFIG.public_base_url, f"当前 {CONFIG.public_base_url}，必须是 GitHub 能访问到的地址"),
    ]
    for name, ok, hint in items:
        record("PASS" if ok else "FAIL", name, "" if ok else hint)

    if not CONFIG.public_base_url.startswith("https://"):
        print("  [INFO] 当前用 http 暴露：GitHub 能投递，但报文与密钥会明文经过公网，建议前置 Caddy/Nginx 上 https")

    print(f"  [INFO] 检查项名称 CHECK_RUN_NAME：{CONFIG.check_run_name}")
    return CONFIG


def check_health(public_base):
    print("\n二、服务可达")
    try:
        resp = requests.get(f"{public_base}/health", timeout=8)
    except requests.RequestException as exc:
        record("FAIL", "GET /health", f"{type(exc).__name__}: {exc}")
        return
    if resp.status_code != 200:
        record("FAIL", "GET /health", f"HTTP {resp.status_code}")
        return
    data = (resp.json() or {}).get("data") or {}
    record("PASS", "GET /health", f"HTTP 200，模型 {data.get('llm_model')}")
    record("PASS" if data.get("llm_ready") else "FAIL", "服务侧模型就绪", str(data.get("llm_ready")))
    record("PASS" if data.get("webhook_verify") else "FAIL", "服务侧 webhook 验签已开启", str(data.get("webhook_verify")))
    queue = data.get("queue") or {}
    if queue:
        print(f"  [INFO] 队列：workers={queue.get('workers')} depth={queue.get('depth')} pending={queue.get('pending')}")


def check_webhook(repo, public_base, token):
    print("\n三、Webhook 已注册")
    if not token:
        record("FAIL", "仓库 hooks", "缺少 GITHUB_TOKEN，无法查询")
        return
    status, body = call("get", f"/repos/{repo}/hooks", token)
    if status != 200:
        record("FAIL", "仓库 hooks", f"HTTP {status}")
        return
    hooks = _loads(body, [])
    wanted = f"{public_base}/webhook/github"
    for hook in hooks if isinstance(hooks, list) else []:
        url = ((hook.get("config") or {}).get("url")) or ""
        events = hook.get("events") or []
        if url.rstrip("/") == wanted:
            record("PASS", "webhook 地址匹配", url)
            record("PASS" if "pull_request" in events else "FAIL", "订阅 pull_request 事件", ", ".join(events) or "未订阅任何事件")
            record("PASS" if hook.get("active") else "FAIL", "webhook 处于启用状态", str(hook.get("active")))
            return
    record("FAIL", "webhook 地址匹配", f"未找到指向 {wanted} 的 hook（现有 {len(hooks) if isinstance(hooks, list) else 0} 条）")


def check_check_run_and_protection(repo, branch, check_name, token):
    print("\n四、检查项与分支保护")
    if not token:
        record("FAIL", "检查项上报情况", "缺少 GITHUB_TOKEN，无法查询")
        return
    status, body = call("get", f"/repos/{repo}/branches/{branch}", token)
    head_sha = ((_loads(body, {}).get("commit") or {}).get("sha")) if status == 200 else ""
    if not head_sha:
        record("FAIL", f"读取分支 {branch}", f"HTTP {status}")
        return

    # 状态是上报在 PR 提交上的，受保护分支自己的提交通常没有，因此把打开的 PR 也纳入检查
    candidates = [head_sha]
    status, body = call("get", f"/repos/{repo}/pulls?state=open&per_page=5", token)
    if status == 200:
        for pr in _loads(body, []) if isinstance(_loads(body, []), list) else []:
            sha = ((pr.get("head") or {}).get("sha")) or ""
            if sha and sha not in candidates:
                candidates.append(sha)

    hit = ""
    for sha in candidates:
        status, body = call("get", f"/repos/{repo}/commits/{sha}/status", token)
        contexts = [item.get("context") for item in _loads(body, {}).get("statuses", [])] if status == 200 else []
        if check_name in contexts:
            hit = sha
            break
    record(
        "PASS" if hit else "FAIL",
        f"{check_name} 已在上报过",
        f"提交 {hit[:8]}" if hit else "还没上报过，先让一个 PR 触发审查",
    )

    status, body = call("get", f"/repos/{repo}/branches/{branch}/protection", token)
    if status == 200:
        contexts = ((_loads(body, {}).get("required_status_checks") or {}).get("contexts")) or []
        ok = check_name in contexts
        record("PASS" if ok else "FAIL", "分支保护已要求该检查项", ", ".join(contexts) or "未设置任何必需检查")
        if not ok:
            print("  [INFO] 下一步：python scripts/setup_branch_protection.py --branch", branch)
    elif status == 404:
        record("FAIL", "分支保护已开启", "尚未开启，配置前请确认检查项已上报过")
    else:
        record("FAIL", "读取分支保护", f"HTTP {status}（token 需要 admin 权限）")


def main():
    parser = argparse.ArgumentParser(description="上线前自检（只读）")
    parser.add_argument("--repo", default="", help="owner/repo，默认从 git origin 推断")
    parser.add_argument("--branch", default="main", help="受保护分支")
    parser.add_argument("--base-url", default="", help="公网地址，默认取 PUBLIC_BASE_URL")
    parser.add_argument("--token", default=default_setting("github_token", ""), help="GitHub token，默认取 GITHUB_TOKEN")
    parser.add_argument("--check-name", default="", help="检查项名称，默认取 CHECK_RUN_NAME")
    args = parser.parse_args()

    config = check_local_config()
    repo = args.repo or detect_repo()
    check_name = args.check_name or config.check_run_name
    public_base = (args.base_url or config.public_base_url).rstrip("/")
    api_url = config.github_api_url or DEFAULT_API_URL

    print(f"\n目标：仓库 {repo or '（未识别）'}，分支 {args.branch}，检查项 {check_name or DEFAULT_CHECK_NAME}，公网 {public_base}")
    if api_url != DEFAULT_API_URL:
        print(f"API：{api_url}")

    if not repo:
        record("FAIL", "识别仓库", "请在仓库目录内运行，或用 --repo 指定")

    check_health(public_base)
    if repo:
        check_webhook(repo, public_base, args.token)
        check_check_run_and_protection(repo, args.branch, check_name or DEFAULT_CHECK_NAME, args.token)

    failed = RESULTS.count("FAIL")
    print(f"\n结果：{len(RESULTS) - failed} 项通过，{failed} 项未通过")
    if failed:
        print("提示：按上面标 FAIL 的项逐条处理后重跑本脚本；这些都是「不做就挡不住合并」的环节。")
        return 1
    print("上线前置条件全部满足。")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
