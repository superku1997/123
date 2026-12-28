"""AI 代码审查闸门（Flask 校验服务）。

链路：Git Push / 手动调用 → 拉取代码 → 分析 diff → 加载用例（支持 AI 生成）
      → 大模型评估风险 → 用例校验 → 输出报告 → 放行或阻断。
"""
import hashlib
import hmac
import json
import threading
import traceback
from datetime import datetime

from flask import Flask, Response, jsonify, request, send_file

from cases import load_cases
from config import CONFIG, now_str
from gitops import EMPTY_TREE, commit_list, diff_between, revert_patch, sync_repo
from report import save_report
from reviewer import assess_risk, decide, generate_cases, validate_cases, verify_risk
from tasks import TASKS, all_tasks, find, get, new_task, update

app = Flask(__name__)


def _start_task(repo_url, before, after, source):
    if not repo_url:
        return jsonify({"code": 400, "msg": "缺少 repo_url"}), 400
    task = new_task(repo_url, before or "", after or "", source)
    threading.Thread(target=_run, args=(task["id"],), daemon=True).start()
    return jsonify({"code": 0, "msg": "任务已受理", "data": {"task_id": task["id"]}}), 202


def _build_revert(task_id, repo_path, diff_info, decision):
    """被阻断时生成反向补丁与一键回滚命令；放行或没有基线时返回 None。"""
    if decision.get("allowed") or diff_info["base"] == EMPTY_TREE:
        return None
    patch = revert_patch(repo_path, diff_info["base"], diff_info["target"])
    if not patch.strip():
        return None

    patch_path = CONFIG.report_dir / f"{task_id}.revert.patch"
    patch_path.write_text(patch, encoding="utf-8")
    commits = commit_list(repo_path, diff_info["base"], diff_info["target"])

    if len(commits) <= 1:
        revert_cmd = f"git revert --no-edit {diff_info['target']}"
    else:
        revert_cmd = (
            f"git revert --no-commit {diff_info['base']}..{diff_info['target']}\n"
            f'git commit -m "revert: 回滚 AI 审查阻断的变更"'
        )
    return {
        "patch_file": str(patch_path),
        "revert_cmd": revert_cmd,
        "apply_cmd": f'git apply "{patch_path}"',
        "commits": commits,
    }


def _run(task_id):
    task = get(task_id)
    try:
        update(task_id, state="running", stage="拉取代码")
        repo_path = sync_repo(task["repo_url"], task["after"] or None)

        update(task_id, stage="分析变更")
        diff_info = diff_between(repo_path, task["before"], task["after"])
        if not diff_info["diff"].strip():
            update(task_id, state="success", stage="完成", decision={"action": "无变更", "allowed": True}, finished_at=now_str())
            return

        update(task_id, stage="加载用例")
        cases = load_cases()
        cases += generate_cases(diff_info, cases)

        update(task_id, stage="风险评估")
        risk = verify_risk(diff_info, assess_risk(diff_info))

        update(task_id, stage="用例校验")
        case_results = validate_cases(diff_info, cases)
        decision = decide(risk, case_results)

        update(task_id, stage="生成回滚方案")
        revert = _build_revert(task_id, repo_path, diff_info, decision)

        update(task_id, stage="输出报告")
        save_report(task, diff_info, risk, case_results, decision, revert)

        update(
            task_id,
            # 流程跑完只代表“技术上没出错”，是否放行看 decision.allowed；
            # 被拦住时标记 blocked，避免 CI 只读 state 就误判为通过
            state="blocked" if not decision.get("allowed") else "success",
            stage="完成",
            risk=risk,
            decision=decision,
            revert=revert,
            case_count=len(case_results),
            finished_at=now_str(),
        )
    except Exception as exc:  # noqa: BLE001 任务线程需兜住所有异常并回传
        update(
            task_id,
            state="failed",
            stage="异常",
            error=f"{exc}\n{traceback.format_exc(limit=3)}",
            finished_at=now_str(),
        )


@app.get("/")
def index():
    rows = []
    for task in all_tasks():
        decision = task.get("decision") or {}
        action = decision.get("action", "-")
        rows.append(
            f"<tr><td>{task['id']}</td><td>{task['repo_url']}</td>"
            f"<td>{task['stage']}</td><td>{task['state']}</td><td>{action}</td>"
            f"<td>{task['created_at']}</td>"
            f"<td><a href='/reports/{task['id']}'>报告</a></td></tr>"
        )
    body = "".join(rows) or "<tr><td colspan='7'>暂无任务</td></tr>"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>AI 代码审查闸门</title><style>
body{{background:#0f1115;color:#e6e8ee;font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;padding:32px}}
h1{{font-size:20px}}table{{border-collapse:collapse;width:100%;margin-top:16px}}
th,td{{border-bottom:1px solid #262c36;padding:10px 12px;text-align:left;font-size:13px}}
th{{color:#8b93a7;font-weight:500}}a{{color:#6ea8fe;text-decoration:none}}
</style></head><body><h1>AI 代码审查闸门</h1>
<table><tr><th>任务</th><th>仓库</th><th>阶段</th><th>状态</th><th>结论</th><th>创建时间</th><th></th></tr>
{body}</table></body></html>"""


@app.get("/health")
def health():
    return jsonify(
        {
            "code": 0,
            "data": {
                "service": "ai-gate",
                "llm_model": CONFIG.llm_model,
                "llm_ready": bool(CONFIG.llm_api_key) or CONFIG.llm_mock,
                "webhook_verify": bool(CONFIG.webhook_secret),
                "risk_block_levels": sorted(CONFIG.risk_block_levels),
                "min_pass_rate": CONFIG.min_pass_rate,
            },
        }
    )


@app.post("/webhook/github")
def github_webhook():
    raw = request.get_data()
    # [安全] 未配置密钥时直接拒绝，而不是跳过验签（历史实现是 if secret: ... 无密钥即放行）
    if not CONFIG.webhook_secret:
        return jsonify({"code": 503, "msg": "服务未配置 GITHUB_WEBHOOK_SECRET，已拒绝处理"}), 503
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(CONFIG.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return jsonify({"code": 401, "msg": "签名校验失败"}), 401

    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return jsonify({"code": 0, "msg": "pong"})
    if event and event != "push":
        return jsonify({"code": 0, "msg": f"忽略事件 {event}"})

    payload = json.loads(raw or b"{}")
    repo = payload.get("repository") or {}
    repo_url = repo.get("clone_url") or repo.get("html_url")
    before = payload.get("before", "")
    after = payload.get("after") or (payload.get("head_commit") or {}).get("id", "")
    return _start_task(repo_url, before, after, source="webhook")


@app.post("/api/review")
def manual_review():
    # [安全] 未配置 API_TOKEN 时直接拒绝，避免任何人都能触发仓库审查（消耗 LLM 额度、拉取任意仓库）
    if not CONFIG.api_token:
        return jsonify({"code": 503, "msg": "服务未配置 API_TOKEN，已拒绝处理"}), 503
    if request.headers.get("X-API-Token", "") != CONFIG.api_token:
        return jsonify({"code": 401, "msg": "缺少或错误的 X-API-Token"}), 401
    body = request.get_json(silent=True) or {}
    return _start_task(body.get("repo_url"), body.get("before"), body.get("after"), source="manual")


@app.get("/api/tasks")
def list_tasks():
    # 默认只回最近 20 条摘要，历史长了接口也不会变重；需要更多用 ?limit=
    # 夹到 1~200：limit=0 会让切片变空、负数会变成“从末尾取”，都不是调用方想要的
    limit = request.args.get("limit", type=int) or 20
    limit = max(1, min(limit, 200))
    rows = all_tasks()
    return jsonify({"code": 0, "total": len(rows), "data": rows[:limit]})


@app.get("/api/tasks/<task_id>")
def task_detail(task_id):
    task = find(task_id)
    if not task:
        return jsonify({"code": 404, "msg": f"任务不存在：{task_id}"}), 404
    return jsonify({"code": 0, "data": task})


@app.get("/reports/<task_id>")
def report_html(task_id):
    path = CONFIG.report_dir / f"{task_id}.html"
    if not path.exists():
        return jsonify({"code": 404, "msg": "报告不存在"}), 404
    return send_file(path)


@app.get("/reports/<task_id>.md")
def report_md(task_id):
    path = CONFIG.report_dir / f"{task_id}.md"
    if not path.exists():
        return jsonify({"code": 404, "msg": "报告不存在"}), 404
    return Response(path.read_text(encoding="utf-8"), mimetype="text/markdown; charset=utf-8")


@app.get("/reports/<task_id>.json")
def report_json(task_id):
    path = CONFIG.report_dir / f"{task_id}.json"
    if not path.exists():
        return jsonify({"code": 404, "msg": "报告不存在"}), 404
    return Response(path.read_text(encoding="utf-8"), mimetype="application/json; charset=utf-8")


@app.get("/reports/<task_id>.revert.patch")
def report_patch(task_id):
    path = CONFIG.report_dir / f"{task_id}.revert.patch"
    if not path.exists():
        return jsonify({"code": 404, "msg": "回滚补丁不存在"}), 404
    return send_file(path, mimetype="text/plain; charset=utf-8")


if __name__ == "__main__":
    print(f"AI 代码审查闸门启动：http://{CONFIG.host}:{CONFIG.port}")
    print(f"大模型：{CONFIG.llm_model} | 密钥：{'已配置' if CONFIG.llm_api_key else '未配置'} | Mock：{CONFIG.llm_mock}")
    app.run(host=CONFIG.host, port=CONFIG.port, debug=False, threaded=True)
