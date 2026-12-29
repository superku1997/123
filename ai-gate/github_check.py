"""GitHub Check Runs 上报：把审查结论写回 PR 的 checks 面板。

只有配置了 GITHUB_TOKEN 才会真的发请求，未配置时全部退化为空操作，
本地演示、单元验证和未开通 App 的仓库都不受影响。

真正让「阻断」生效还需要在仓库分支保护里把 CHECK_RUN_NAME 对应的检查设为必需，
否则它只是一条展示信息，不会挡住合并。
"""
from datetime import datetime, timezone

import requests

from config import CONFIG

CONCLUSIONS = {"success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required"}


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


def create_check_run(repo_full_name, head_sha, title, summary=""):
    """创建 in_progress 的检查项，返回 check run id；未启用时返回 None。"""
    if not enabled():
        return None
    data = _request(
        "post",
        f"/repos/{repo_full_name}/check-runs",
        {
            "name": CONFIG.check_run_name,
            "head_sha": head_sha,
            "status": "in_progress",
            "started_at": _now(),
            "output": {"title": title[:255], "summary": (summary or title)[:65535]},
        },
    )
    return data.get("id")


def complete_check_run(repo_full_name, check_run_id, conclusion, title, summary="", details_url=""):
    """把检查项置为 completed；conclusion 决定 PR 是否被标记为不通过。"""
    if not enabled() or not check_run_id:
        return
    if conclusion not in CONCLUSIONS:
        conclusion = "neutral"
    payload = {
        "name": CONFIG.check_run_name,
        "status": "completed",
        "conclusion": conclusion,
        "completed_at": _now(),
        "output": {"title": title[:255], "summary": (summary or title)[:65535]},
    }
    if details_url:
        payload["details_url"] = details_url
    _request("patch", f"/repos/{repo_full_name}/check-runs/{check_run_id}", payload)
