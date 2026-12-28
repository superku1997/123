"""任务状态管理：内存态 + reports/tasks.json 轻量索引（重启后仍可回溯）。

只落索引（状态、结论、错误摘要），报告正文仍以 .md/.json/.html 存在 reports/ 下。
索引最多保留最近 MAX_RECORDS 条，避免文件无限增长。
"""
import json
import os
import threading
import uuid
from datetime import datetime

from config import CONFIG

_LOCK = threading.Lock()
TASKS = {}
MAX_RECORDS = 200

STAGES = ["排队", "拉取代码", "分析变更", "加载用例", "风险评估", "用例校验", "输出报告"]


def _index_path():
    return CONFIG.report_dir / "tasks.json"


def _load():
    """启动时把历史索引读回内存；文件损坏就当空，不影响主流程。

    重启会杀掉执行线程，遗留的 pending/running 任务不会自己结束，
    这里统一标成「中断」，避免接口里永远挂着一个 running 的僵尸任务。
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
        if item.get("state") in ("pending", "running"):
            item["state"] = "failed"
            item["stage"] = "中断"
            item["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            item["error"] = "服务重启，任务在执行中被中断（不会自动恢复，请重新触发）"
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


def all_tasks():
    return sorted(TASKS.values(), key=lambda item: item.get("created_at") or "", reverse=True)


_load()
