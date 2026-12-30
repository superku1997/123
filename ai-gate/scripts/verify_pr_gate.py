"""本地闭环验证 PR 门禁：假 GitHub API + 真实 webhook 回放。

不依赖公网，也不需要真实的 GitHub App：
- 用 Flask 测试客户端直接打 /webhook/github，报文与 GitHub 真实投递同构（含 HMAC 签名）
- 在本机起一个极简 HTTP 服务冒充 GitHub Check Runs 接口，记录收到的请求

验证三件事：
1. pull_request 事件能受理，并按 head.sha 审查（不审 merge commit）
2. 检查项先 in_progress、后 completed，conclusion 与审查结论一致
3. 同一 head.sha 重复投递不会重复执行（幂等），也不会重复上报

用法：python scripts/verify_pr_gate.py
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CALLS = []
CALL_LOCK = threading.Lock()
SECRET = "verify-secret"
TOKEN = "verify-token"
# 去重索引已持久化到 reports/tasks.json，本地重复执行时同一提交会被判成「已审过」。
# 每轮用一个独立的仓库名，保证脚本可反复执行，不受历史任务影响。
RUN_TAG = uuid.uuid4().hex[:8]


class FakeGitHub(BaseHTTPRequestHandler):
    """冒充 GitHub Check Runs 接口，把收到的请求原样记下来供断言。"""

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw or b"{}")

    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        with CALL_LOCK:
            CALLS.append({"method": "POST", "path": self.path, "payload": self._body()})
        self._reply(201, {"id": 9001})

    def do_PATCH(self):
        with CALL_LOCK:
            CALLS.append({"method": "PATCH", "path": self.path, "payload": self._body()})
        self._reply(200, {"id": 9001})

    def log_message(self, *args):  # 静默，避免刷屏
        pass


def git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def wait_task(getter, task_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = getter(task_id)
        if task and task["state"] in ("success", "blocked", "failed"):
            return task
        time.sleep(0.5)
    return getter(task_id)


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{('：' + detail) if detail else ''}")
    return ok


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{server.server_address[1]}"

    # 必须在 import config 之前设置：config 是在导入时读取环境变量的
    os.environ["LLM_MOCK"] = "1"
    os.environ["GITHUB_TOKEN"] = "fake-token"
    os.environ["GITHUB_API_URL"] = api
    os.environ["GITHUB_WEBHOOK_SECRET"] = SECRET
    os.environ["PUBLIC_BASE_URL"] = "http://gate.local"
    os.environ["API_TOKEN"] = TOKEN

    from app import app as gate
    from config import CONFIG
    from tasks import all_tasks, get

    check_name = CONFIG.check_run_name
    head = git(ROOT, "rev-parse", "HEAD")
    base = git(ROOT, "rev-parse", f"{head}~1") if head else ""
    if not head:
        raise SystemExit("当前目录不是 git 仓库，无法构造 PR 报文")

    payload = {
        "action": "opened",
        "number": 7,
        "repository": {
            "full_name": f"demo/ai-gate-{RUN_TAG}",
            "clone_url": str(ROOT),
            "html_url": str(ROOT),
        },
        "pull_request": {
            "html_url": "https://github.com/demo/ai-gate/pull/7",
            "head": {"sha": head},
            "base": {"sha": base or head},
        },
    }
    raw = json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest(),
        "Content-Type": "application/json",
    }

    client = gate.test_client()
    print(f"回放 pull_request 事件：{base[:8] or '空基线'} → {head[:8]}")
    resp = client.post("/webhook/github", data=raw, headers=headers)
    body = resp.get_json() or {}
    task_id = (body.get("data") or {}).get("task_id")
    if not task_id:
        raise SystemExit(f"未受理：{resp.status_code} {body}")
    print(f"任务已受理：{task_id}")

    task = wait_task(get, task_id)
    decision = task.get("decision") or {}
    risk = task.get("risk") or {}
    print(f"任务结束：state={task['state']}，结论={decision.get('action')}，风险={risk.get('risk_level')}")

    time.sleep(0.5)
    with CALL_LOCK:
        calls = list(CALLS)
    starts = [c for c in calls if c["method"] == "POST"]
    finishes = [c for c in calls if c["method"] == "POST"]

    ok = True
    ok &= check("受理了 pull_request 事件", resp.status_code == 202, f"HTTP {resp.status_code}")
    ok &= check("按 head.sha 上报状态", bool(starts) and starts[0]["path"].endswith(f"/statuses/{head}"))
    ok &= check(
        "先上报 pending",
        bool(starts) and starts[0]["payload"].get("state") == "pending",
    )
    ok &= check(
        "最终上报结论",
        len(starts) > 1 and starts[-1]["payload"].get("state") in ("success", "failure"),
    )
    expected = "success" if decision.get("allowed") else "failure"
    ok &= check(
        "结论与审查结果一致",
        len(starts) > 1 and starts[-1]["payload"].get("state") == expected,
        f"state={starts[-1]['payload'].get('state') if len(starts) > 1 else '-'}，期望 {expected}",
    )
    ok &= check(
        "详情链接指向报告",
        len(starts) > 1 and (starts[-1]["payload"].get("target_url") or "").endswith(f"/reports/{task_id}"),
    )
    ok &= check(
        "上下文名与 CHECK_RUN_NAME 一致",
        bool(starts) and starts[0]["payload"].get("context") == check_name,
        f"context={starts[0]['payload'].get('context') if starts else '-'}",
    )

    before_count = len(all_tasks())
    again = client.post("/webhook/github", data=raw, headers=headers).get_json() or {}
    data = again.get("data") or {}
    ok &= check("重复投递返回原任务（幂等）", data.get("deduped") is True and data.get("task_id") == task_id)
    ok &= check("重复投递没有新建任务", len(all_tasks()) == before_count)
    ok &= check("重复投递没有重复上报", len([c for c in CALLS if c["method"] == "POST"]) == len(starts))

    bad = dict(payload, action="closed")
    bad_raw = json.dumps(bad).encode()
    bad_headers = dict(headers, **{"X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), bad_raw, hashlib.sha256).hexdigest()})
    ignore = client.post("/webhook/github", data=bad_raw, headers=bad_headers).get_json() or {}
    ok &= check("非 opened/synchronize/reopened 不触发", "忽略" in (ignore.get("msg") or ""), ignore.get("msg", ""))

    # ---- 重试：模拟「进程重启把执行中任务标成中断」后的人工重跑 ----
    posts_before = len([c for c in CALLS if c["method"] == "POST"])
    retry = client.post(f"/api/tasks/{task_id}/retry", headers={"X-API-Token": TOKEN})
    ok &= check("重试接口受理", retry.status_code == 202, f"HTTP {retry.status_code}")
    retried = wait_task(get, task_id)
    ok &= check("重试后重新跑完", retried["state"] in ("success", "blocked"), retried["state"])
    ok &= check("重试计数 +1", retried.get("retry_count") == 1, str(retried.get("retry_count")))
    ok &= check(
        "重试新建检查项（不复用旧结论）",
        len([c for c in CALLS if c["method"] == "POST"]) > posts_before,
    )
    unauthed = client.post(f"/api/tasks/{task_id}/retry")
    ok &= check("重试必须带 API Token", unauthed.status_code == 401, f"HTTP {unauthed.status_code}")

    # ---- 人工放行：必须可追溯，且只对已结束的任务生效 ----
    posts_before = len([c for c in CALLS if c["method"] == "POST"])
    no_reason = client.post(f"/api/tasks/{task_id}/override", headers={"X-API-Token": TOKEN}, json={"actor": "qa"})
    ok &= check("人工放行必须写理由", no_reason.status_code == 400, f"HTTP {no_reason.status_code}")
    ok &= check("缺理由时不回写状态", len([c for c in CALLS if c["method"] == "POST"]) == posts_before)

    unauthed = client.post(f"/api/tasks/{task_id}/override", json={"actor": "qa", "reason": "已人工确认"})
    ok &= check("人工放行必须带 API Token", unauthed.status_code == 401, f"HTTP {unauthed.status_code}")

    allowed = client.post(
        f"/api/tasks/{task_id}/override",
        headers={"X-API-Token": TOKEN},
        json={"actor": "qa-张三", "reason": "已线下确认仅影响内部测试环境"},
    )
    ok &= check("人工放行成功", allowed.status_code == 200, f"HTTP {allowed.status_code}")
    last = [c for c in CALLS if c["method"] == "POST"][-1]
    ok &= check("放行后状态为 success", last["payload"].get("state") == "success", str(last["payload"].get("state")))
    ok &= check("放行描述可追溯到人", "qa-张三" in (last["payload"].get("description") or ""))
    saved = get(task_id) or {}
    ok &= check(
        "放行记录落盘",
        (saved.get("override") or {}).get("actor") == "qa-张三" and bool((saved.get("override") or {}).get("at")),
    )

    server.shutdown()
    print("\n结果：" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
