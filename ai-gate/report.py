"""报告输出：Markdown / JSON / HTML 三种形态，落地到 reports 目录。"""
import html
import json
import re

from config import CONFIG, now_str

RISK_LABEL = {"high": "高风险", "medium": "中风险", "low": "低风险"}
VERDICT_LABEL = {"pass": "通过", "fail": "不通过", "skip": "跳过"}


def build_markdown(task, diff_info, risk, case_results, decision, revert=None, review=None):
    pr = task.get("pr") or {}
    lines = [
        f"# 代码变更审查报告 {task['id']}",
        "",
        f"- 仓库：{task['repo_url']}",
    ]
    if pr:
        lines.append(f"- 来源：Pull Request #{pr.get('number')}（{pr.get('html_url') or '无链接'}）")
    lines += [
        f"- 对比范围：`{diff_info['base'][:8]}` → `{diff_info['target'][:8]}`",
        f"- 变更统计：{diff_info['stat'] or '无'}",
        f"- 生成时间：{now_str()}",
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
    if review:
        lines += [
            "复核意见（**不参与阻断决策**，结论以上面的首次评估为准）：",
            "",
            f"复核判定：{RISK_LABEL.get(review.get('risk_level'), review.get('risk_level'))}（{review.get('score')} 分）",
            "",
        ]
        if review.get("reasons"):
            lines += ["复核保留的问题：", ""] + [f"- {item}" for item in review["reasons"]] + [""]
        if review.get("dropped"):
            lines += ["复核剔除的误判：", ""] + [f"- {item}" for item in review["dropped"]] + [""]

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


def _inline(text):
    """处理行内语法：先转义，再还原粗体与行内代码。"""
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    return text


def _cells(line):
    return [item.strip() for item in line.strip().strip("|").split("|")]


def _table(header, rows):
    head = "".join(f"<th>{_inline(item)}</th>" for item in header)
    body = "".join(
        "<tr>" + "".join(f"<td>{_inline(item)}</td>" for item in row) + "</tr>"
        for row in rows
    )
    return (
        '<div class="tablewrap"><table>'
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody>"
        "</table></div>"
    )


def _md_to_html(markdown_text):
    """把报告用到的 Markdown 子集转成 HTML（标题/列表/表格/代码块/引用/段落）。

    不引第三方库：报告里的语法是我们自己生成的，覆盖这几种就够。
    """
    lines = markdown_text.splitlines()
    out = []
    i, total = 0, len(lines)
    while i < total:
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue

        # 代码块
        if stripped.startswith("```"):
            i += 1
            buf = []
            while i < total and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            out.append(f'<pre class="code"><code>{html.escape(chr(10).join(buf))}</code></pre>')
            continue

        # 表格：当前行以 | 开头，且下一行是分隔行
        if stripped.startswith("|") and i + 1 < total and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            header = _cells(lines[i])
            i += 2
            rows = []
            while i < total and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            out.append(_table(header, rows))
            continue

        # 标题
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            i += 1
            continue

        # 引用
        if stripped.startswith(">"):
            out.append(f"<blockquote>{_inline(stripped[1:].strip())}</blockquote>")
            i += 1
            continue

        # 列表（无序 / 有序）
        if re.match(r"^[-*]\s+", stripped) or re.match(r"^\d+\.\s+", stripped):
            ordered = bool(re.match(r"^\d+\.\s+", stripped))
            items = []
            while i < total:
                match = re.match(r"^(?:[-*]|\d+\.)\s+(.*)$", lines[i].strip())
                if not match:
                    break
                items.append(f"<li>{_inline(match.group(1))}</li>")
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue

        # 段落：连续非空、非语法行合并
        buf = []
        while i < total:
            current = lines[i].strip()
            if not current or re.match(r"^(#{1,4}\s|[-*]\s|\d+\.\s|>|\||```)", current):
                break
            buf.append(current)
            i += 1
        if buf:
            out.append(f"<p>{_inline(' '.join(buf))}</p>")
        else:
            i += 1

    return "\n".join(out)


def build_html(markdown_text, task, risk, decision):
    """把 Markdown 报告渲染成排版宽松的 HTML，便于直接阅读与演示。"""
    css = """
    :root{--bg:#0f1115;--panel:#161a21;--line:#252b35;--text:#e6e8ee;--muted:#96a0b1;--accent:#5b8cff}
    *{box-sizing:border-box}
    body{margin:0;background:var(--bg);color:var(--text);
         font:15px/1.75 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
         -webkit-font-smoothing:antialiased}
    .wrap{max-width:1060px;margin:0 auto;padding:44px 32px 96px}
    header{padding-bottom:22px;border-bottom:1px solid var(--line)}
    h1{margin:0 0 16px;font-size:24px;font-weight:650;letter-spacing:.2px}
    h1 .id{color:var(--muted);font-size:14px;font-weight:400;margin-left:10px}
    h2{margin:46px 0 18px;font-size:18px;font-weight:600;padding-bottom:10px;border-bottom:1px solid var(--line)}
    h3{margin:26px 0 10px;font-size:15px;font-weight:600;color:#cfd8e3}
    p{margin:14px 0}
    ul,ol{margin:14px 0;padding-left:22px}
    li{margin:7px 0}
    .chips{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
    .badge{display:inline-block;padding:5px 14px;border-radius:999px;font-size:13px;font-weight:600}
    .block{background:#f2555a1f;color:#ff8b8f;border:1px solid #f2555a55}
    .allow{background:#2ecc7122;color:#5ee39a;border:1px solid #2ecc7155}
    .chip{padding:5px 12px;border-radius:999px;font-size:13px;background:#1b2130;color:#a9b6c9;border:1px solid var(--line)}
    .meta{color:var(--muted);font-size:13px;margin-top:14px;line-height:1.9}
    .tablewrap{margin:18px 0;overflow-x:auto;border:1px solid var(--line);border-radius:10px}
    table{width:100%;border-collapse:collapse;font-size:14px;background:var(--panel)}
    th{text-align:left;font-weight:600;color:#c7d0dd;background:#1b2029;padding:13px 16px;
       border-bottom:1px solid var(--line);white-space:nowrap}
    td{padding:13px 16px;border-bottom:1px solid #1e242e;vertical-align:top}
    tbody tr:last-child td{border-bottom:none}
    tbody tr:nth-child(even){background:#141821}
    td:last-child{color:#b6c0cf;font-size:13.5px;min-width:300px;line-height:1.7}
    blockquote{margin:16px 0;padding:12px 18px;border-left:3px solid var(--accent);
               background:#141a25;color:#c3cddb;border-radius:0 8px 8px 0}
    code{background:#1b2029;border:1px solid var(--line);padding:1px 6px;border-radius:5px;
         font:13px/1.6 Consolas,"Courier New",monospace;color:#d7e0ee}
    pre.code{background:#12161d;border:1px solid var(--line);border-radius:10px;
             padding:16px 18px;overflow-x:auto}
    pre.code code{background:none;border:none;padding:0;white-space:pre}
    """
    badge_class = "allow" if decision["allowed"] else "block"
    risk_level = RISK_LABEL.get(risk.get("risk_level"), risk.get("risk_level") or "-")
    body = _md_to_html(re.sub(r"^#\s+.*\n", "", markdown_text, count=1))
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>审查报告 {task['id']}</title><style>{css}</style></head>
<body><div class="wrap">
<header>
<h1>代码变更审查报告<span class="id">{task['id']}</span></h1>
<div class="chips">
<span class="badge {badge_class}">{html.escape(decision['action'])}</span>
<span class="chip">{html.escape(str(risk_level))} · {risk.get('score', '-')} 分</span>
<span class="chip">用例通过率 {decision['pass_rate']:.0%}</span>
<span class="chip">{decision['passed']} 通过 / {decision['failed']} 不通过 / {decision['skipped']} 跳过</span>
</div>
<div class="meta">{html.escape(task['repo_url'])} · {html.escape(diff_brief(task))} · 生成于 {now_str()}</div>
</header>
{body}
</div></body></html>"""


def diff_brief(task):
    base = (task.get("before") or "HEAD~1")[:8]
    target = (task.get("after") or "HEAD")[:8]
    return f"{base} → {target}"


def save_report(task, diff_info, risk, case_results, decision, revert=None, review=None):
    markdown_text = build_markdown(task, diff_info, risk, case_results, decision, revert, review)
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
        "review": review,
        "cases": case_results,
        "decision": decision,
        "revert": revert,
    }
    (CONFIG.report_dir / f"{task['id']}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return markdown_text
