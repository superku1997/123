"""任务状态管理（内存态，够本地演示使用）。"""
import threading
import uuid
from datetime import datetime

_LOCK = threading.Lock()
TASKS = {}

STAGES = ["排队", "拉取代码", "分析变更", "加载用例", "风险评估", "用例校验", "输出报告"]


def new_task(repo_url, before, after, source):
    task_id = "R" + datetime.now().strftime("%m%d%H%M%S") + uuid.uuid4().hex[:4].upper()
    task = {
        "id": task_id,
        "repo_url": repo_url,
        "before": before,
        "after": after,
        "source": source,
        "state": "pending",
        "stage": "排队",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": None,
        "risk": None,
        "decision": None,
        "error": None,
    }
    with _LOCK:
        TASKS[task_id] = task
    return task


def update(task_id, **fields):
    with _LOCK:
        TASKS[task_id].update(fields)


def get(task_id):
    return TASKS.get(task_id)


def all_tasks():
    return sorted(TASKS.values(), key=lambda item: item["created_at"], reverse=True)
