"""GitHub 状态上报：把审查结论写回 PR 的 checks 面板。

用 Commits Status API（`/repos/{repo}/statuses/{sha}`）而不是 Check Runs：
Check Run 只能由 GitHub App 创建，个人访问令牌（PAT）调用会返回
403「You must authenticate via a GitHub App.」，而 status 接口 PAT 即可。

只有配置了 GITHUB_TOKEN 才会真的发请求，未配置时全部退化为空操作，
本地演示、单元验证都不受影响。

要让「阻断」真正生效，还需要在仓库分支保护里把 CHECK_RUN_NAME 对应的状态设为必需，
否则它只是一条展示信息，不会挡住合并。
"""
from datetime import datetime, timezone

import requests

from config import CONFIG

# GitHub 的 description 上限 140 字符，超出会被接口截断或报错
MAX_DESCRIPTION = 140


class GitHubError(RuntimeError):
    pass


def enabled():
    return bool(CONFIG.github_token)


def _headers():
    return {
        "Authorization": f"Bearer {CONFIG.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _request(method, path, payload):
    resp = requests.request(
        method,
        f"{CONFIG.github_api_url}{path}",
        headers=_headers(),
        json=payload,
        timeout=CONFIG.github_timeout,
    )
    if resp.status_code >= 300:
        raise GitHubError(f"GitHub 接口 {resp.status_code}：{resp.text[:300]}")
    return resp.json() if resp.content else {}


def _description(title, summary):
    text = title.strip()
    first = next((line.strip() for line in (summary or "").splitlines() if line.strip()), "")
    if first and first != text:
        text = f"{text}：{first}"
    return text[:MAX_DESCRIPTION]


def start_status(repo_full_name, head_sha, title, summary="", target_url=""):
    """受理即上报 pending，PR 页面立刻显示「审查中」；未启用时返回 None。"""
    if not enabled() or not head_sha:
        return None
    payload = {
        "state": "pending",
        "context": CONFIG.check_run_name,
        "description": _description(title, summary),
    }
    if target_url:
        payload["target_url"] = target_url
    _request("post", f"/repos/{repo_full_name}/statuses/{head_sha}", payload)
    return head_sha


def finish_status(repo_full_name, head_sha, conclusion, title, summary="", target_url=""):
    """回写最终状态：allowed 之外的结论一律记 failure，宁拦不放。"""
    if not enabled() or not head_sha:
        return
    state = "success" if conclusion in ("success", "neutral", "skipped") else "failure"
    payload = {
        "state": state,
        "context": CONFIG.check_run_name,
        "description": _description(title, summary),
    }
    if target_url:
        payload["target_url"] = target_url
    _request("post", f"/repos/{repo_full_name}/statuses/{head_sha}", payload)
