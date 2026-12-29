"""本地模拟一次 Push 事件：调用 Flask 校验服务并跟踪任务进度。

用法：
    python scripts/trigger_push.py                       # 审查最近一次提交
    python scripts/trigger_push.py --before HEAD~2       # 指定对比范围
    python scripts/trigger_push.py --repo https://github.com/xxx/yyy --before <sha> --after <sha>
"""
import argparse
import time
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent


def resolve(host, task_id):
    while True:
        resp = requests.get(f"{host}/api/tasks/{task_id}", timeout=10).json()
        task = resp["data"]
        print(f"  [{task['stage']}] {task['state']}")
        if task["state"] in ("success", "blocked", "failed"):
            return task
        time.sleep(1.5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="http://127.0.0.1:9400")
    parser.add_argument("--repo", default=str(REPO_ROOT), help="本地路径或远程仓库地址（默认本服务所在仓库）")
    parser.add_argument("--before", default="HEAD~1")
    parser.add_argument("--after", default="HEAD")
    args = parser.parse_args()

    print(f"触发审查：{args.repo}  {args.before} → {args.after}")
    resp = requests.post(
        f"{args.host}/api/review",
        json={"repo_url": args.repo, "before": args.before, "after": args.after},
        timeout=15,
    )
    body = resp.json()
    if body.get("code") != 0:
        print(f"触发失败：{body}")
        return
    task_id = body["data"]["task_id"]
    print(f"任务已创建：{task_id}\n")

    task = resolve(args.host, task_id)
    if task["state"] == "failed":
        print(f"\n执行失败：{task.get('error')}")
        return

    risk = task.get("risk") or {}
    decision = task.get("decision") or {}
    print("\n===== 审查结论 =====")
    print(f"风险等级：{risk.get('risk_level')}（{risk.get('score')} 分）")
    print(f"处理结果：{decision.get('action')}")
    print(f"用例情况：通过 {decision.get('passed')} / 不通过 {decision.get('failed')} / 跳过 {decision.get('skipped')}")
    if decision.get("blocked_reasons"):
        print("阻断原因：" + "；".join(decision["blocked_reasons"]))
    print(f"报告地址：{args.host}/reports/{task_id}")

    if not decision.get("allowed"):
        report = requests.get(f"{args.host}/reports/{task_id}.json", timeout=15).json()
        revert = report.get("revert") or {}
        if revert:
            print("\n----- 回滚方案 -----")
            print(f"补丁文件：{revert['patch_file']}")
            print("一键回滚：")
            for line in revert["revert_cmd"].splitlines():
                print(f"  {line}")


if __name__ == "__main__":
    main()
