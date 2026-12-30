"""一键配置分支保护：把 AI 审查的 Check Run 设为必需检查项。

顺序很重要，配错会让所有 PR 被永久卡住：
1. 服务已部署，且 GitHub 能访问到（webhook 投递得通、状态能回写）
2. 该分支上至少有一次 PR 触发过审查，这个状态真实上报过一次
3. 用有 admin 权限的 token：经典 PAT 需 repo 权限；细粒度 token 需 Administration: Read and write

脚本对自己的行为负责：设置前先确认「这个状态在候选提交上真的上报过」，
设置后再回读一次确认生效，避免出现「配了一个永不出现的检查项，所有 PR 卡死」。
第 2 步不满足时默认拒绝执行，确认要提前配置才加 --force。

用法：
    python scripts/setup_branch_protection.py                       # token 取环境变量 GITHUB_TOKEN
    python scripts/setup_branch_protection.py --token <PAT>         # 只放开必需检查项，其余规则不动
    python scripts/setup_branch_protection.py --strict              # 同时要求分支与 main 同步才能合并
    python scripts/setup_branch_protection.py --dry-run             # 只看现状与前置校验，不发修改请求
    python scripts/setup_branch_protection.py --remove              # 撤销必需检查，解除卡死
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DEFAULT_CHECK_NAME = "ai-gate/risk-review"
DEFAULT_API_URL = "https://api.github.com"


def default_setting(name, fallback):
    """先读环境变量，再读 .env 里的配置，读不到才用兜底值。

    直接 os.getenv 拿不到 .env 里的值（.env 由 config.py 加载），
    这正是「token 明明填了，脚本却报缺少 token」的常见原因。
    环境变量的优先级最高，这样显式传 GITHUB_TOKEN="" 也能真正关掉。
    """
    env_key = name.upper()
    if env_key in os.environ:
        return os.environ[env_key]
    try:
        from config import CONFIG

        value = getattr(CONFIG, name, None)
        if value:
            return value
    except Exception:  # noqa: BLE001 没有 config/.env 时退化为兜底值
        pass
    return fallback


def detect_repo():
    """从当前仓库的 origin 解析出 owner/repo，避免手填出错。"""
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    url = (proc.stdout or "").strip()
    if not url:
        return ""
    url = url.removesuffix(".git").rstrip("/")
    if url.startswith("git@"):  # git@github.com:owner/repo
        url = url.split(":", 1)[-1]
    parts = url.split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else ""


def call(method, path, token, payload=None, api_url=DEFAULT_API_URL):
    resp = requests.request(
        method,
        f"{api_url}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json=payload,
        timeout=20,
    )
    body = resp.text
    try:
        body = json.dumps(resp.json(), ensure_ascii=False, indent=2)
    except ValueError:
        pass
    return resp.status_code, body


def _json(body):
    try:
        return json.loads(body)
    except (ValueError, TypeError):
        return {}


def preflight(repo, branch, check_name, token, api_url):
    """设置前的前置校验，返回 (结论, 说明列表)。

    结论分三档，决定了能不能用 --force 越过：
    - ok   ：可以配置
    - soft ：检查项还没上报过，--force 可以越过（有卡死 PR 的风险）
    - hard ：token/仓库/分支本身不可用，必须修好再来

    最关键的一条：目标 check 必须已经在该分支最新提交上报过。
    GitHub 对「必需检查」的判断是「这次提交上有没有这个 check」，
    从未出现过的检查项会让 PR 永远停在等待状态，比不配还糟。
    """
    notes = []
    hard = False
    soft = False

    status, body = call("get", f"/repos/{repo}", token, api_url=api_url)
    if status == 200:
        info = _json(body)
        admin = (info.get("permissions") or {}).get("admin")
        default_branch = info.get("default_branch")
        notes.append(f"仓库可读：{info.get('full_name')}，默认分支 {default_branch}，admin 权限：{admin}")
        if admin is False:
            notes.append("token 没有 admin 权限，无法修改分支保护")
            hard = True
    elif status in (401, 403, 404):
        notes.append(f"读取仓库失败（HTTP {status}）：token 无效、无权限或仓库不存在")
        hard = True
    else:
        notes.append(f"读取仓库返回 HTTP {status}，继续尝试")

    status, body = call("get", f"/repos/{repo}/branches/{branch}", token, api_url=api_url)
    head_sha = ""
    if status == 200:
        head_sha = ((_json(body).get("commit") or {}).get("sha")) or ""
        notes.append(f"分支 {branch} 最新提交：{head_sha[:8] or '未知'}")
    else:
        notes.append(f"读取分支失败（HTTP {status}）：请确认分支名是 {branch}")
        return "hard", notes

    if not head_sha:
        notes.append("拿不到分支最新提交，无法校验检查项是否上报过")
        return "hard", notes

    # check 是报在 PR 的提交上的，受保护分支自己的提交通常没有 check。
    # 因此把「目标分支最新提交 + 最近打开的 PR 提交」都作为查证对象。
    candidates = [head_sha]
    status, body = call("get", f"/repos/{repo}/pulls?state=open&per_page=5", token, api_url=api_url)
    if status == 200:
        for pr in _json(body) if isinstance(_json(body), list) else []:
            sha = ((pr.get("head") or {}).get("sha")) or ""
            if sha and sha not in candidates:
                candidates.append(sha)
        notes.append(f"一并检查最近打开的 PR 提交 {len(candidates) - 1} 个")

    total = 0
    for sha in candidates:
        # 用 combined status 而不是 check-runs：PAT 无法创建 check run，只会上报 commit status
        status, body = call("get", f"/repos/{repo}/commits/{sha}/status", token, api_url=api_url)
        if status != 200:
            notes.append(f"查询 {sha[:8]} 的状态失败（HTTP {status}），无法确认是否上报过")
            soft = True
            continue
        contexts = [item.get("context") for item in _json(body).get("statuses", [])]
        if check_name in contexts:
            total += 1
            notes.append(f"提交 {sha[:8]} 上存在名为 {check_name} 的状态")

    if not total:
        notes.append(f"所有候选提交上都没有 {check_name}：先让这个分支上的 PR 触发一次审查，看到 check 出现后再配置")
        soft = True

    if hard:
        return "hard", notes
    return ("soft" if soft else "ok"), notes


def main():
    parser = argparse.ArgumentParser(description="把 AI 审查 check 设为分支保护的必需检查项")
    parser.add_argument("--token", default=default_setting("github_token", ""), help="有 admin 权限的 GitHub token，默认取 GITHUB_TOKEN")
    parser.add_argument("--repo", default="", help="owner/repo，默认从 git origin 推断")
    parser.add_argument("--branch", default="main", help="要保护的分支")
    parser.add_argument("--check-name", default=DEFAULT_CHECK_NAME, help="检查项名称，要与 CHECK_RUN_NAME 一致")
    parser.add_argument("--api-url", default=default_setting("github_api_url", DEFAULT_API_URL), help="GitHub API 地址，企业版填 https://host/api/v3")
    parser.add_argument("--strict", action="store_true", help="同时要求分支最新，才能合并")
    parser.add_argument("--dry-run", action="store_true", help="只读现状，不提交修改")
    parser.add_argument("--force", action="store_true", help="跳过「检查项尚未上报过」的拦截（有卡死 PR 的风险）")
    parser.add_argument("--remove", action="store_true", help="撤销必需检查（PR 被卡死时用）")
    args = parser.parse_args()

    if not args.token:
        raise SystemExit("缺少 token：用 --token 传入，或设置环境变量 GITHUB_TOKEN")

    repo = args.repo or detect_repo()
    if not repo:
        raise SystemExit("无法确定仓库，请用 --repo owner/repo 指定")

    api_url = args.api_url.rstrip("/")
    print(f"仓库：{repo}    分支：{args.branch}    检查项：{args.check_name}    API：{api_url}")

    if not args.remove:
        mode, notes = preflight(repo, args.branch, args.check_name, args.token, api_url)
        print("\n[前置校验]")
        for note in notes:
            print(f"  - {note}")
        if mode == "hard":
            print("\n结论：前置校验未通过（权限或仓库不可用），未做任何修改。")
            return 1
        if mode == "soft" and not args.force:
            print("\n结论：前置校验未通过，未做任何修改。确认要提前配置（例如先配后跑）再加 --force。")
            return 2
        if mode == "soft":
            print("\n警告：--force 跳过前置校验，可能会让 PR 一直停在等待检查项的状态。")

    status, body = call("get", f"/repos/{repo}/branches/{args.branch}/protection", args.token, api_url=api_url)
    print(f"\n[现状] GET .../branches/{args.branch}/protection -> {status}")
    print(body)

    if status == 403:
        print("\n结论：token 没有仓库 admin 权限，或分支保护未对该仓库开放（私有仓库需升级套餐）")
        return 1
    if status == 404:
        print("\n说明：分支保护尚未开启，接下来只开启「必需检查」这一项，其他规则保持不变")

    if status == 200:
        checks = _json(body).get("required_status_checks") or {}
        current = ", ".join(checks.get("contexts") or []) or "（未设置）"
        print(f"\n当前必需检查：{current}")

    if args.dry_run:
        print("\n--dry-run：未提交任何修改")
        return 0

    path = f"/repos/{repo}/branches/{args.branch}/protection/required_status_checks"
    if args.remove:
        status, body = call("delete", path, args.token, api_url=api_url)
        print(f"\n[撤销] DELETE {path} -> {status}")
        print(body)
        return 0 if status in (200, 204) else 1

    payload = {"strict": bool(args.strict), "contexts": [args.check_name]}
    status, body = call("put", path, args.token, payload, api_url=api_url)
    print(f"\n[提交] PUT {path} -> {status}")
    print(body)

    if status == 404:
        # 分支保护从未开启时，子接口一律 404，必须先整体开启再写入必需检查
        full_path = f"/repos/{repo}/branches/{args.branch}/protection"
        full = {
            "required_status_checks": payload,
            "enforce_admins": False,
            "required_pull_request_reviews": None,
            "restrictions": None,
        }
        status, body = call("put", full_path, args.token, full, api_url=api_url)
        print(f"[回退] 分支保护未开启，改为 PUT {full_path} -> {status}")
        print(str(body)[:400])

    if status not in (200, 201):
        print("\n结论：设置失败，分支保护未生效")
        return 1

    # 回读确认：PUT 返回 200 不代表 contexts 真的写进去了（权限/参数都可能被静默忽略）
    status, body = call("get", f"/repos/{repo}/branches/{args.branch}/protection", args.token, api_url=api_url)
    contexts = (_json(body).get("required_status_checks") or {}).get("contexts") or []
    if args.check_name in contexts:
        print(f"\n校验通过：{args.branch} 的必需检查已包含 {args.check_name}")
        print("提示：该 check 必须已经真实上报过一次，否则仍然会判定为缺失、PR 停在等待状态。")
        return 0

    print(f"\n校验未通过：回读到的必需检查为 {contexts or '（空）'}，请用 --dry-run 复查")
    return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
