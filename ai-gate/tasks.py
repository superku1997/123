"""任务状态管理：内存态 + reports/tasks.json 轻量索引（重启后仍可回溯）。

只落索引（状态、结论、错误摘要），报告正文仍以 .md/.json/.html 存在 reports/ 下。
索引最多保留最近 MAX_RECORDS 条，避免文件无限增长。

重启语义（队列持久化的关键）：
- pending（已受理、还没开始跑）保留原状态，由 app 启动时重新入队，任务不丢；
- running（跑了一半被杀）无法安全续跑，统一标「中断」并记录到 INTERRUPTED，
  交给 app 收尾对应的 check run，避免 PR 上留下永远 in_progress 的检查项。
"""
import json
import os
import threading
import uuid
from datetime import datetime

from config import CONFIG, CST, now_str

_LOCK = threading.Lock()
TASKS = {}
# 启动时被判定为「执行中被打断」的任务 id，供 app 收尾 check run / 提示可重试
INTERRUPTED = []
MAX_RECORDS = 200

STAGES = ["排队", "拉取代码", "分析变更", "加载用例", "风险评估", "用例校验", "输出报告"]


def _index_path():
    return CONFIG.report_dir / "tasks.json"


def _load():
    """启动时把历史索引读回内存；文件损坏就当空，不影响主流程。

    pending 是「已受理但未开始执行」，重启后可以安全重新入队，必须保留；
    running 已经产生过副作用（check run、报告半成品），一律标成中断等人工重试。
    """
    path = _index_path()
    if not path.exists():
        return
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    interrupted = False
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("state") == "running":
            item["state"] = "failed"
            item["stage"] = "中断"
            item["finished_at"] = now_str()
            item["error"] = "服务重启，任务在执行中被中断（不会自动续跑，请调用 retry 重试）"
            INTERRUPTED.append(item["id"])
            interrupted = True
        TASKS[item["id"]] = item
    if interrupted:
        _save()



def _save():
    """原子写入索引：先写临时文件再替换，避免写到一半进程被杀留下半截 JSON。"""
    path = _index_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(
            TASKS.values(), key=lambda item: item.get("created_at") or "", reverse=True
        )[:MAX_RECORDS]
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        # 落盘失败不阻断审查流程，内存态仍然可用
        pass


def new_task(repo_url, before, after, source, pr=None):
    task_id = "R" + datetime.now(CST).strftime("%m%d%H%M%S") + uuid.uuid4().hex[:4].upper()
    task = {
        "id": task_id,
        "repo_url": repo_url,
        "before": before,
        "after": after,
        "source": source,
        "pr": pr,
        "check_run_id": None,
        "state": "pending",
        "stage": "排队",
        "created_at": now_str(),
        "finished_at": None,
        "risk": None,
        "decision": None,
        "error": None,
    }
    with _LOCK:
        TASKS[task_id] = task
        _save()
    return task


def update(task_id, **fields):
    with _LOCK:
        TASKS[task_id].update(fields)
        _save()


def get(task_id):
    return TASKS.get(task_id)


def find(task_id):
    """按 id 查任务，容忍大小写与首尾空格。

    历史 id 形如 R1225...（R+数字1），手抄时容易被看成 RI（大写 i），
    接口层做一次宽松匹配，避免因为一个字符就报「任务不存在」。
    """
    if not task_id:
        return None
    task = TASKS.get(task_id)
    if task:
        return task
    wanted = task_id.strip().upper()
    return next((item for key, item in TASKS.items() if key.upper() == wanted), None)


def find_by_pr(repo_full_name, head_sha):
    """按「仓库 + 提交」反查已受理的任务，用于 webhook 重复投递去重。

    刻意查持久索引而不是进程内字典：服务重启后 GitHub 仍可能重投同一个事件，
    只有从 tasks.json 反查才能继续幂等，否则会重复烧模型额度、重复上报检查项。
    """
    if not repo_full_name or not head_sha:
        return None
    for item in all_tasks():
        pr = item.get("pr") or {}
        if pr.get("repo_full_name") == repo_full_name and pr.get("head_sha") == head_sha:
            return item
    return None


def pending_tasks():
    """尚未开始执行的任务，按受理先后排序，供启动时恢复队列。"""
    return sorted(
        (item for item in TASKS.values() if item.get("state") == "pending"),
        key=lambda item: item.get("created_at") or "",
    )


def all_tasks():
    return sorted(TASKS.values(), key=lambda item: item.get("created_at") or "", reverse=True)


_load()
