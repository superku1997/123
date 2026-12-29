"""AI 代码审查闸门（Flask 校验服务）。

链路：Git Push / 手动调用 → 拉取代码 → 分析 diff → 加载用例（支持 AI 生成）
      → 大模型评估风险 → 用例校验 → 输出报告 → 放行或阻断。
"""
import hashlib
import hmac
import json
import queue
import threading
import traceback
from datetime import datetime

from flask import Flask, Response, jsonify, request, send_file

import github_check
from cases import load_cases
from config import CONFIG, now_str
from gitops import EMPTY_TREE, GitError, commit_list, diff_between, merge_base, revert_patch, sync_repo
from report import save_report
from reviewer import assess_risk, decide, generate_cases, validate_cases, verify_risk
from tasks import INTERRUPTED, all_tasks, find, find_by_pr, get, new_task, pending_tasks, update

app = Flask(__name__)

# 任务队列：受理与执行解耦。webhook 只管写入队（状态已落盘），由固定数量的
# worker 串起来跑，避免突发推送时几十个线程同时打模型接口。
_WORK_QUEUE = queue.Queue()
_WORKERS = CONFIG.gate_workers
_worker_lock = threading.Lock()
_workers_started = False

# 生产用 gunicorn 启动（app:app），`__main__` 里的恢复逻辑不会执行；
# 用「首个请求前跑一次」兜住：本地 python app.py 与容器部署走同一条恢复路径。
_recover_lock = threading.Lock()
_recovered = False


def _ensure_workers():
    """懒启动 worker：首次受理任务或服务启动时各调一次，重复调用无副作用。"""
    global _workers_started
    with _worker_lock:
        if _workers_started:
            return
        for index in range(_WORKERS):
            threading.Thread(target=_worker_loop, name=f"gate-worker-{index}", daemon=True).start()
        _workers_started = True


def _worker_loop():
    while True:
        task_id = _WORK_QUEUE.get()
        try:
            _run(task_id)
        except Exception:  # noqa: BLE001 worker 线程不能死，单任务异常已在 _run 内兜住
            traceback.print_exc()
        finally:
            _WORK_QUEUE.task_done()


def _enqueue(task_id):
    _ensure_workers()
    _WORK_QUEUE.put(task_id)


def _recover_on_start():
    """进程启动时做两件事：把中断任务的检查项收尾，把排队中的任务重新入队。

    中断任务不能自动续跑（已经产生过半成品副作用），但必须把 check run 结掉，
    否则 PR 上那条必需检查永远停在 in_progress，反而卡住合并。
    """
    for task_id in list(INTERRUPTED):
        task = get(task_id) or {}
        error = task.get("error") or "服务重启，任务在执行中被中断"
        _close_check_run(
            task_id,
            task.get("pr") or {},
            task.get("check_run_id"),
            {"allowed": False, "action": "审查中断"},
            {},
            None,
            failed=True,
            reason=error,
        )
    for task in pending_tasks():
        _enqueue(task["id"])


def _recover_once():
    """恢复只能做一次：重复执行会把已入队的任务再入队一遍。"""
    global _recovered
    with _recover_lock:
        if _recovered:
            return
        _recovered = True
    _ensure_workers()
    _recover_on_start()


@app.before_request
def _bootstrap():
    # gunicorn 下没有 __main__，用它保证容器重启后照样恢复排队任务、收尾中断检查项
    _recover_once()


def _pr_base(repo_path, base, head):
    """PR 用两个提交的共同祖先做基线；取不到就退回 base.sha，宁可多审也不少审。"""
    try:
        return merge_base(repo_path, base, head)
    except GitError:
        return base


def _open_check_run(task_id, pr):
    """受理即上报 in_progress，PR 页面立刻能看到「审查中」。

    上报失败只记在任务上，不阻断审查本身：GitHub 挂了不该让门禁连带失效。
    """
    try:
        return github_check.create_check_run(
            pr["repo_full_name"], pr["head_sha"], "AI 风险审查中", "正在拉取代码并评估本次变更风险…"
        )
    except Exception as exc:  # noqa: BLE001 上报属旁路，异常不外抛
        update(task_id, check_run_error=f"创建检查项失败：{exc}")
        return None


def _close_check_run(task_id, pr, check_run_id, decision, risk, revert, failed=False, reason=None):
    """回写最终结论。

    审查本身出错也判 failure：门禁的语义是「没通过就不许合并」，静默放行比误拦危险得多。
    """
    if not pr or not check_run_id:
        return
    allowed = bool(decision.get("allowed")) and not failed
    conclusion = "success" if allowed else "failure"
    title = decision.get("action") or ("通过" if allowed else "阻断")

    lines = []
    if reason:
        lines.append(reason)
    if risk:
        lines.append(f"风险等级：{risk.get('risk_level')}（{risk.get('score')} 分）")
    if decision.get("pass_rate") is not None:
        lines.append(
            f"用例：通过 {decision.get('passed', 0)} / 不通过 {decision.get('failed', 0)} / "
            f"跳过 {decision.get('skipped', 0)}，通过率 {decision['pass_rate']:.0%}"
        )
    lines += [f"- {item}" for item in decision.get("blocked_reasons") or []]
    if revert:
        lines.append(f"回滚命令：`{revert['revert_cmd'].splitlines()[0]}`")

    try:
        github_check.complete_check_run(
            pr["repo_full_name"],
            check_run_id,
            conclusion,
            title,
            "\n".join(lines),
            details_url=f"{CONFIG.public_base_url}/reports/{task_id}",
        )
    except Exception as exc:  # noqa: BLE001
        update(task_id, check_run_error=f"回写检查项失败：{exc}")


def _start_task(repo_url, before, after, source, pr=None):
    if not repo_url:
        return jsonify({"code": 400, "msg": "缺少 repo_url"}), 400
    if pr:
        # 幂等：同一仓库同一提交只审一次。查的是持久索引，重启后依然有效
        existing = find_by_pr(pr.get("repo_full_name"), pr.get("head_sha"))
        if existing:
            return (
                jsonify(
                    {
                        "code": 0,
                        "msg": f"该提交已受理过（{existing['state']}），复用原任务",
                        "data": {"task_id": existing["id"], "deduped": True},
                    }
                ),
                200,
            )

    task = new_task(repo_url, before or "", after or "", source, pr=pr)
    _enqueue(task["id"])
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
    if not task:
        return
    pr = task.get("pr") or {}
    # check_run_id 落盘，进程重启后仍能定位到那条检查项并收尾
    check_run_id = task.get("check_run_id")
    try:
        if pr and not check_run_id:
            check_run_id = _open_check_run(task_id, pr)
            update(task_id, check_run_id=check_run_id)

        update(task_id, state="running", stage="拉取代码")
        repo_path = sync_repo(task["repo_url"], task["after"] or None)

        update(task_id, stage="分析变更")
        before = task["before"]
        if pr:
            before = _pr_base(repo_path, before, task["after"])
        diff_info = diff_between(repo_path, before, task["after"])
        if not diff_info["diff"].strip():
            decision = {"action": "无变更", "allowed": True}
            update(task_id, state="success", stage="完成", decision=decision, finished_at=now_str())
            _close_check_run(task_id, pr, check_run_id, decision, {}, None)
            return

        update(task_id, stage="加载用例")
        cases = load_cases()
        cases += generate_cases(diff_info, cases)

        update(task_id, stage="风险评估")
        risk = assess_risk(diff_info)
        # 复核只做理由清洗，不参与阻断决策。
        # 依据 eval/评测报告.md：复核把误报从 15% 压到 5%，却让漏报从 0% 涨到 25%
        # （5 条高危被降级放行）。支付场景漏报的代价远高于误报，因此决策一律以首评为准。
        review = verify_risk(diff_info, risk)

        update(task_id, stage="用例校验")
        case_results = validate_cases(diff_info, cases)
        decision = decide(risk, case_results)

        update(task_id, stage="生成回滚方案")
        revert = _build_revert(task_id, repo_path, diff_info, decision)

        update(task_id, stage="输出报告")
        save_report(task, diff_info, risk, case_results, decision, revert, review)

        update(
            task_id,
            # 流程跑完只代表“技术上没出错”，是否放行看 decision.allowed；
            # 被拦住时标记 blocked，避免 CI 只读 state 就误判为通过
            state="blocked" if not decision.get("allowed") else "success",
            stage="完成",
            risk=risk,
            review=review,
            decision=decision,
            revert=revert,
            case_count=len(case_results),
            finished_at=now_str(),
        )
        _close_check_run(task_id, pr, check_run_id, decision, risk, revert)
    except Exception as exc:  # noqa: BLE001 任务线程需兜住所有异常并回传
        update(
            task_id,
            state="failed",
            stage="异常",
            error=f"{exc}\n{traceback.format_exc(limit=3)}",
            finished_at=now_str(),
        )
        _close_check_run(task_id, pr, check_run_id, {"allowed": False, "action": "审查异常"}, {}, None, failed=True)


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
                # 队列可观测：depth 长期大于 0 说明 worker 不够，需要调 GATE_WORKERS
                "queue": {"workers": _WORKERS, "depth": _WORK_QUEUE.qsize(), "pending": len(pending_tasks())},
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

    payload = json.loads(raw or b"{}")
    if event == "pull_request":
        return _handle_pull_request(payload)
    if event and event != "push":
        return jsonify({"code": 0, "msg": f"忽略事件 {event}"})

    repo = payload.get("repository") or {}
    repo_url = repo.get("clone_url") or repo.get("html_url")
    before = payload.get("before", "")
    after = payload.get("after") or (payload.get("head_commit") or {}).get("id", "")
    return _start_task(repo_url, before, after, source="webhook")


def _handle_pull_request(payload):
    """PR 事件：opened / synchronize / reopened 都代表「有新代码待合入」，都要重新审。

    审查范围严格取 head.sha → 用 base.sha 与 head.sha 的共同祖先做基线。
    不审 GitHub 生成的 merge commit：那是「合并之后的样子」，不是这个 PR 带进来的改动。
    """
    action = payload.get("action", "")
    if action not in ("opened", "synchronize", "reopened"):
        return jsonify({"code": 0, "msg": f"忽略 pull_request.{action}"})

    pr = payload.get("pull_request") or {}
    repo = payload.get("repository") or {}
    head_sha = (pr.get("head") or {}).get("sha") or ""
    base_sha = (pr.get("base") or {}).get("sha") or ""
    if not head_sha or not base_sha:
        return jsonify({"code": 400, "msg": "PR 报文中缺少 head/base sha"}), 400

    pr_info = {
        "number": payload.get("number"),
        "repo_full_name": repo.get("full_name") or "",
        "head_sha": head_sha,
        "html_url": pr.get("html_url") or "",
    }
    repo_url = repo.get("clone_url") or repo.get("html_url")
    return _start_task(repo_url, base_sha, head_sha, source="pull_request", pr=pr_info)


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


@app.post("/api/tasks/<task_id>/retry")
def retry_task(task_id):
    """重跑一条已结束的任务。

    主要用途：进程重启把「执行中」的任务标成中断（无法自动续跑），
    人工确认后可以原 id 重跑，报告与检查项都会被新的结果覆盖。
    """
    if not CONFIG.api_token:
        return jsonify({"code": 503, "msg": "服务未配置 API_TOKEN，已拒绝处理"}), 503
    if request.headers.get("X-API-Token", "") != CONFIG.api_token:
        return jsonify({"code": 401, "msg": "缺少或错误的 X-API-Token"}), 401
    task = find(task_id)
    if not task:
        return jsonify({"code": 404, "msg": f"任务不存在：{task_id}"}), 404
    if task.get("state") in ("pending", "running"):
        return jsonify({"code": 409, "msg": f"任务当前状态为 {task['state']}，无需重试"}), 409

    update(
        task_id,
        state="pending",
        stage="排队",
        error=None,
        finished_at=None,
        # 旧检查项在失败/中断时已收尾，重试必须新建一条，否则会把旧结论覆盖回去
        check_run_id=None,
        risk=None,
        review=None,
        decision=None,
        revert=None,
        retried_at=now_str(),
        retry_count=(task.get("retry_count") or 0) + 1,
    )
    _enqueue(task_id)
    return jsonify({"code": 0, "msg": "已重新入队", "data": {"task_id": task_id}}), 202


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
    print(f"队列：{_WORKERS} 个 worker，恢复排队任务 {len(pending_tasks())} 条，中断任务 {len(INTERRUPTED)} 条")
    _recover_once()
    app.run(host=CONFIG.host, port=CONFIG.port, debug=False, threaded=True)
