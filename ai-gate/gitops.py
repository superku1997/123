"""Git 操作：拉取/更新代码、切提交、生成 diff。"""
import re
import shutil
import subprocess
from pathlib import Path

from config import CONFIG

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitError(RuntimeError):
    pass


def _git(args, cwd=None):
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} 执行失败：{proc.stderr.strip()[:400]}")
    return proc.stdout


def ssh_url(repo_url):
    """把 https://github.com/owner/repo(.git) 改写成 git@github.com:owner/repo.git。

    私有仓库用 Deploy Key 时，GitHub 的 push 报文里给的仍是 https 地址，
    直接 clone 会要求账号密码；按 GIT_SSH_HOSTS 配置改写成 SSH，走挂载进容器的私钥。
    """
    if not CONFIG.git_ssh_hosts:
        return repo_url
    match = re.match(r"^https?://([^/:]+)(?::\d+)?/(.+?)/?$", repo_url)
    if not match:
        return repo_url
    host, path = match.group(1).lower(), match.group(2)
    if host not in CONFIG.git_ssh_hosts:
        return repo_url
    if not path.endswith(".git"):
        path += ".git"
    return "git@%s:%s" % (host, path)


def sync_repo(repo_url, ref=None):
    """本地路径直接使用；远程地址则克隆到 workspaces 下并更新。"""
    repo_url = ssh_url(repo_url)
    local = Path(repo_url)
    if local.exists():
        # 本地路径（含仓库内子目录）直接使用，不做 checkout，避免改动使用者当前工作区
        try:
            root = _git(["rev-parse", "--show-toplevel"], cwd=local if local.is_dir() else local.parent)
            return Path(root.strip())
        except GitError:
            pass

    name = re.sub(r"[^0-9A-Za-z._-]", "_", repo_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"))
    repo_path = CONFIG.workspace_dir / (name or "repo")
    if (repo_path / ".git").exists():
        _git(["remote", "set-url", "origin", repo_url], cwd=repo_path)
        _git(["fetch", "--all", "--prune"], cwd=repo_path)
    else:
        if repo_path.exists():
            shutil.rmtree(repo_path)
        _git(["clone", "--quiet", repo_url, str(repo_path)])
    if ref:
        _git(["checkout", "--force", ref], cwd=repo_path)
    return repo_path


def diff_between(repo_path, before, after):
    """返回 betwteen 两个提交之间的变更内容、文件清单与提交记录。"""
    base = EMPTY_TREE if (not before or set(before) <= {"0"}) else before
    target = after or "HEAD"

    diff_text = _git(["diff", "--unified=3", base, target], cwd=repo_path)
    name_status = _git(["diff", "--name-status", base, target], cwd=repo_path)
    stat = _git(["diff", "--shortstat", base, target], cwd=repo_path).strip()
    commits = ""
    if base != EMPTY_TREE:
        commits = _git(["log", "--pretty=format:%h %s", f"{base}..{target}"], cwd=repo_path).strip()

    files = []
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append({"change": parts[0], "path": parts[-1]})

    return {
        "base": base,
        "target": target,
        "diff": diff_text,
        "files": files,
        "stat": stat,
        "commits": commits,
        "after_files": _file_contents(repo_path, target, files),
    }


def merge_base(repo_path, base, head):
    """取两个提交的共同祖先，作为 PR 场景的对比基线。

    直接拿 base 分支的最新提交做基线，会把「别人在 base 分支上的提交」也算进本次变更，
    审出来的范围和 PR 页面显示的不一致；用 merge-base 才是这个 PR 真正带进来的改动。
    """
    if not base or not head:
        return base
    return _git(["merge-base", base, head], cwd=repo_path).strip() or base


def revert_patch(repo_path, base, target):
    """生成把 target 回退到 base 的补丁，也就是撤销本次变更。"""
    return _git(["diff", "--binary", target, base], cwd=repo_path)


def commit_list(repo_path, base, target):
    """返回 base..target 之间的提交，形如 ['abc1234 提交说明', ...]。"""
    if not base or base == EMPTY_TREE:
        return []
    text = _git(["log", "--pretty=format:%h %s", f"{base}..{target}"], cwd=repo_path).strip()
    return [line for line in text.splitlines() if line.strip()]


TEXT_SUFFIX = {".py", ".js", ".ts", ".tsx", ".java", ".go", ".kt", ".php", ".rb", ".cs"}


def _file_contents(repo_path, ref, files, limit=12000):
    """取变更后文件的完整内容，供模型判断最终状态（比 diff 更不容易读反方向）。"""
    contents = {}
    for item in files:
        path = item["path"]
        if item["change"] == "D" or Path(path).suffix.lower() not in TEXT_SUFFIX:
            continue
        try:
            contents[path] = _git(["show", f"{ref}:{path}"], cwd=repo_path)[:limit]
        except GitError:
            continue
    return contents
