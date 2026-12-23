"""报告输出：Markdown / JSON / HTML 三种形态，落地到 reports 目录。"""
import html
import json
from datetime import datetime

from config import CONFIG

RISK_LABEL = {"high": "高风险", "medium": "中风险", "low": "低风险"}
VERDICT_LABEL = {"pass": "通过", "fail": "不通过", "skip": "跳过"}


def build_markdown(task, diff_info, risk, case_results, decision, revert=None):
    lines = [
        f"# 代码变更审查报告 {task['id']}",
        "",
        f"- 仓库：{task['repo_url']}",
        f"- 对比范围：`{diff_info['base'][:8]}` → `{diff_info['target'][:8]}`",
        f"- 变更统计：{diff_info['stat'] or '无'}",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## 一、结论",
        "",
        f"**{decision['action']}**（风险等级：{RISK_LABEL.get(risk['risk_level'], risk['risk_level'])} / {risk['score']} 分；"
        f"用例通过率 {decision['pass_rate']:.0%}，{decision['passed']} 通过 / {decision['failed']} 不通过 / {decision['skipped']} 跳过）",
        "",
    ]
    if decision["blocked_reasons"]:
        lines += ["阻断原因：", ""] + [f"- {item}" for item in decision["blocked_reasons"]] + [""]
    if risk.get("summary"):
        lines += [f"> {risk['summary']}", ""]

    lines += ["## 二、变更文件", ""]
    if diff_info["files"]:
        lines += ["| 类型 | 文件 |", "| --- | --- |"]
        lines += [f"| {item['change']} | {item['path']} |" for item in diff_info["files"]]
    else:
        lines.append("（无文件变更）")
    lines += ["", "## 三、风险评估", "", f"风险等级：**{RISK_LABEL.get(risk['risk_level'], risk['risk_level'])}**（{risk['score']} 分）", ""]
    if risk.get("reasons"):
        lines += ["风险点：", ""] + [f"{idx}. {item}" for idx, item in enumerate(risk["reasons"], 1)] + [""]
    if risk.get("focus_areas"):
        lines += ["回归重点：", ""] + [f"- {item}" for item in risk["focus_areas"]] + [""]
    if risk.get("dropped"):
        lines += ["复核阶段剔除的误判：", ""] + [f"- {item}" for item in risk["dropped"]] + [""]

    lines += ["## 四、用例校验", ""]
    if case_results:
        lines += ["| 用例 | 模块 | 来源 | 结果 | 依据 |", "| --- | --- | --- | --- | --- |"]
        for item in case_results:
            evidence = (item.get("evidence") or "").replace("|", "/").replace("\n", " ")
            lines.append(
                f"| {item['case_id']} {item['title']} | {item['module']} | {item['source']} | "
                f"{VERDICT_LABEL.get(item['verdict'], item['verdict'])} | {evidence} |"
            )
        suggestion_items = [item for item in case_results if item.get("suggestion")]
        if suggestion_items:
            lines += ["", "修复建议：", ""] + [f"- {item['case_id']}：{item['suggestion']}" for item in suggestion_items]
    else:
        lines.append("（无可用用例）")

    lines += ["", "## 五、处理建议", ""]
    if decision["allowed"]:
        lines += ["- 变更未命中阻断规则，可进入提测流程", "- 按上面回归重点补跑接口用例"]
    else:
        lines += [
            "- 本次变更被阻断，请先修复下列问题后重新提交",
        ] + [f"- {item}" for item in decision["blocked_reasons"]] + [
            "- 修复后重新触发 /api/review 复检",
        ]

    if revert:
        lines += [
            "",
            "## 六、回滚方案",
            "",
            f"- 回滚补丁：`{revert['patch_file']}`（已生成，内容是本次变更的反向补丁）",
            "",
            "方式一：按提交回滚（保留历史，推荐）",
            "",
            "```bash",
            revert["revert_cmd"],
            "```",
            "",
            "方式二：打补丁回滚（不改写历史）",
            "",
            "```bash",
            revert["apply_cmd"],
            "```",
        ]
        if revert.get("commits"):
            lines += ["", "涉及提交：", ""] + [f"- {item}" for item in revert["commits"]]

    lines.append("")
    return "\n".join(lines)


def build_html(markdown_text, task, risk, decision):
    """简洁的 HTML 报告，方便直接给前端/面试演示看。"""
    css = """
    body{margin:0;background:#0f1115;color:#e6e8ee;font:14px/1.7 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
    .wrap{max-width:920px;margin:0 auto;padding:36px 28px 64px}
    h1{font-size:22px;margin:0 0 18px}
    .badge{display:inline-block;padding:4px 12px;border-radius:999px;font-size:13px;font-weight:600}
    .block{background:#f2555a1f;color:#ff8b8f;border:1px solid #f2555a55}
    .allow{background:#2ecc7122;color:#5ee39a;border:1px solid #2ecc7155}
    .meta{color:#9aa3b2;font-size:13px;margin:10px 0 22px}
    pre{background:#181c23;border:1px solid #262c36;border-radius:10px;padding:20px;white-space:pre-wrap;word-break:break-word}
    code{background:#181c23;padding:2px 6px;border-radius:4px}
    """
    badge_class = "allow" if decision["allowed"] else "block"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>审查报告 {task['id']}</title><style>{css}</style></head>
<body><div class="wrap">
<h1>代码变更审查报告 <span style="color:#8b93a7;font-size:15px">{task['id']}</span></h1>
<div><span class="badge {badge_class}">{html.escape(decision['action'])}</span></div>
<div class="meta">{html.escape(task['repo_url'])} · {html.escape(diff_brief(task))} · 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
<pre>{html.escape(markdown_text)}</pre>
</div></body></html>"""


def diff_brief(task):
    base = (task.get("before") or "HEAD~1")[:8]
    target = (task.get("after") or "HEAD")[:8]
    return f"{base} → {target}"


def save_report(task, diff_info, risk, case_results, decision, revert=None):
    markdown_text = build_markdown(task, diff_info, risk, case_results, decision, revert)
    (CONFIG.report_dir / f"{task['id']}.md").write_text(markdown_text, encoding="utf-8")
    (CONFIG.report_dir / f"{task['id']}.html").write_text(
        build_html(markdown_text, task, risk, decision), encoding="utf-8"
    )
    payload = {
        "task_id": task["id"],
        "repo_url": task["repo_url"],
        "diff": {
            "base": diff_info["base"],
            "target": diff_info["target"],
            "stat": diff_info["stat"],
            "files": diff_info["files"],
            "commits": diff_info["commits"],
        },
        "risk": risk,
        "cases": case_results,
        "decision": decision,
        "revert": revert,
    }
    (CONFIG.report_dir / f"{task['id']}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return markdown_text
