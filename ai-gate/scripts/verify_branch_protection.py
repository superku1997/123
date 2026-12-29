"""本地闭环验证分支保护脚本：假 GitHub API + 真脚本子进程。

不碰公网、不需要真 token，验证四件事：
1. 检查项从未上报过时，脚本拒绝配置（避免 PR 被永久卡住）
2. --force 才能越过该拦截，且 PUT 的参数只动 required_status_checks
3. 设置后会回读确认，回读不到就报失败
4. --remove 走 DELETE；token 无 admin 权限时给出明确结论并失败退出

用法：python scripts/verify_branch_protection.py
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
CHECK_NAME = "ai-gate/risk-review"
HEAD_SHA = "b3896432aabbccdd"

# 假 GitHub 的可变状态，由测试用例逐条改写
STATE = {
    "admin": True,
    "reported_checks": 0,  # 该提交上已上报过多少次目标检查项
    "contexts": [],  # 当前分支保护的必需检查
    "calls": [],  # 收到的写请求
}
LOCK = threading.Lock()


class FakeGitHub(BaseHTTPRequestHandler):
    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        payload = json.loads(raw or b"{}")
        with LOCK:
            STATE["calls"].append({"method": method, "path": self.path, "payload": payload})
        return payload

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/repos/demo/repo":
            return self._reply(
                200,
                {"full_name": "demo/repo", "default_branch": "main", "permissions": {"admin": STATE["admin"]}},
            )
        if path == "/repos/demo/repo/branches/main":
            return self._reply(200, {"name": "main", "commit": {"sha": HEAD_SHA}})
        if path.startswith("/repos/demo/repo/commits/") and path.endswith("/check-runs"):
            query = parse_qs(parsed.query)
            wanted = (query.get("check_name") or [""])[0]
            total = STATE["reported_checks"] if wanted == CHECK_NAME else 0
            return self._reply(200, {"total_count": total, "check_runs": []})
        if path == "/repos/demo/repo/branches/main/protection":
            if not STATE["admin"]:
                return self._reply(403, {"message": "Resource not accessible by integration"})
            if not STATE["contexts"]:
                return self._reply(404, {"message": "Branch not protected"})
            return self._reply(200, {"required_status_checks": {"strict": False, "contexts": STATE["contexts"]}})
        return self._reply(404, {"message": "Not Found"})

    def do_PUT(self):
        payload = self._record("PUT")
        STATE["contexts"] = list(payload.get("contexts") or [])
        return self._reply(200, {"strict": payload.get("strict", False), "contexts": STATE["contexts"]})

    def do_DELETE(self):
        self._record("DELETE")
        STATE["contexts"] = []
        return self._reply(204, {})

    def log_message(self, *args):
        pass


def reset(**kwargs):
    with LOCK:
        STATE.update({"admin": True, "reported_checks": 0, "contexts": [], "calls": []})
        STATE.update(kwargs)


def run_script(api_url, *extra):
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "setup_branch_protection.py"), "--repo", "demo/repo", "--api-url", api_url, "--token", "fake-token", *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{('：' + detail) if detail else ''}")
    return ok


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{server.server_address[1]}"

    ok = True

    print("场景 1：检查项尚未上报过")
    reset(reported_checks=0)
    code, out = run_script(api)
    ok &= check("拒绝配置", code == 2, f"退出码 {code}")
    ok &= check("没有发起 PUT", not [c for c in STATE["calls"] if c["method"] == "PUT"])
    ok &= check("提示先让 PR 触发一次审查", "先让这个分支上的 PR 触发一次审查" in out)

    print("\n场景 2：--force 越过拦截并回读校验")
    reset(reported_checks=0)
    code, out = run_script(api, "--force")
    puts = [c for c in STATE["calls"] if c["method"] == "PUT"]
    ok &= check("执行成功", code == 0, f"退出码 {code}")
    ok &= check("PUT 参数只含必需检查", bool(puts) and puts[0]["payload"] == {"strict": False, "contexts": [CHECK_NAME]}, str(puts[0]["payload"]) if puts else "无")
    ok &= check("回读校验通过", "校验通过" in out)
    ok &= check("保留 --force 风险提示", "可能会让 PR 一直停在等待检查项" in out)

    print("\n场景 3：检查项已上报 + --strict")
    reset(reported_checks=2)
    code, out = run_script(api, "--strict")
    puts = [c for c in STATE["calls"] if c["method"] == "PUT"]
    ok &= check("执行成功", code == 0, f"退出码 {code}")
    ok &= check("strict 透传", bool(puts) and puts[0]["payload"].get("strict") is True)

    print("\n场景 4：--dry-run 不写")
    reset(reported_checks=1, contexts=["ci/build"])
    code, out = run_script(api, "--dry-run")
    ok &= check("执行成功", code == 0, f"退出码 {code}")
    ok &= check("没有写请求", not STATE["calls"])
    ok &= check("展示当前必需检查", "ci/build" in out)

    print("\n场景 5：--remove")
    reset(reported_checks=1, contexts=[CHECK_NAME])
    code, out = run_script(api, "--remove")
    ok &= check("执行成功", code == 0, f"退出码 {code}")
    ok &= check("走了 DELETE", any(c["method"] == "DELETE" for c in STATE["calls"]))
    ok &= check("必需检查已清空", STATE["contexts"] == [])

    print("\n场景 6：token 无 admin 权限")
    reset(admin=False, reported_checks=1)
    code, out = run_script(api)
    ok &= check("失败退出", code == 1, f"退出码 {code}")
    ok &= check("提示缺少 admin 权限", "admin 权限" in out)

    print("\n场景 7：缺少 token")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "setup_branch_protection.py"), "--repo", "demo/repo", "--api-url", api],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        env={**os.environ, "GITHUB_TOKEN": ""},
    )
    ok &= check("提示缺少 token 并退出", "缺少 token" in (proc.stdout + proc.stderr))

    server.shutdown()
    print("\n结果：" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
