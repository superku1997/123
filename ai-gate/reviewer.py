"""审查核心：风险评估、用例生成、用例校验、放行决策。"""
import json

from config import CONFIG
from llm import chat

RISK_SYSTEM = """TASK=RISK_ASSESSMENT
你是资深支付系统质量负责人，负责在代码提测/合入前做变更风险评估。
只输出 JSON，不要输出任何解释性文字。"""

RISK_USER = """请评估下面这次代码变更的风险。

提交记录：
{commits}

变更文件：
{files}

变更统计：{stat}

代码 diff（"-" 为删除的旧代码，"+" 为新增代码）：
{diff}

变更后的完整代码（判断依据）：
{code}

判定口径：以"变更后的代码是否仍然存在风险"为准，而不是"这次改动看起来大不大"。
已经被本次变更修掉的问题不要再计入风险。
判定 high 的典型情形：变更后仍存在——支付核心链路（下单/回调/退款/签名/金额计算）缺少校验、
缺少幂等、吞异常、硬编码密钥、SQL 字符串拼接、状态机非法流转、破坏对外接口兼容性。
先看这次改动的方向，再看结果：
- 删除或放宽校验（含允许负数、零金额、超限金额入账）、去掉幂等去重、去掉验签、扩大可访问范围 —— 属缺陷，判 high；
- 新增或加强校验、补充幂等、把弱签名换成 HMAC、把普通比较换成常量时间比较 —— 属于修复，不得判 high。
语义等价的改写同样不算风险：`if x != A` 写成 `if x not in (A,)`、提取局部变量或方法、
补充日志/注释/文档字符串、魔法数字提成常量、手动 commit 换成事务上下文管理器。

严格输出如下 JSON：
{{
  "risk_level": "high|medium|low",
  "score": 0 到 100 的整数,
  "blocking": true 或 false,
  "summary": "一句话结论",
  "reasons": ["风险点，必须引用具体文件与函数", "..."],
  "focus_areas": ["回归重点", "..."]
}}"""

CASE_GEN_SYSTEM = """TASK=CASE_GENERATION
你是资深测试架构师，擅长根据代码变更补充针对性测试用例。
只输出 JSON，不要输出任何解释性文字。"""

CASE_GEN_USER = """基于下面这次代码变更，补充最多 {limit} 条最值得跑的测试用例。
已经存在的用例（不要重复，只补充缺口）：
{existing}

变更文件：
{files}

代码 diff：
{diff}

严格输出如下 JSON：
{{"cases": [{{"id": "AI-001", "title": "用例名称", "module": "功能模块", "expect": "验收标准"}}]}}"""

RISK_VERIFY_SYSTEM = """TASK=RISK_VERIFY
你是审查结果的复核人。你的任务是剔除"看起来像风险、但代码里并不存在"的误判。
只输出 JSON，不要输出任何解释性文字。"""

RISK_VERIFY_USER = """下面是本次变更后的完整代码：

{code}

以及一份初步风险清单：
{reasons}

请逐条核对：该风险是否真的存在于上面这份代码中。
- 必须能在代码里指出具体位置，否则判为不成立；
- 问题已被本次变更修掉的、把正常写法误判为缺陷的，都要剔除；
- 只保留真实存在、且影响支付正确性或安全性的问题。

严格输出如下 JSON：
{{
  "kept": [{{"reason": "保留的风险描述", "evidence": "文件:函数 与关键代码"}}],
  "dropped": ["被剔除的误判及原因"],
  "risk_level": "high|medium|low",
  "score": 0 到 100 的整数,
  "summary": "一句话结论",
  "focus_areas": ["回归重点"]
}}"""

CASE_VALIDATE_SYSTEM = """TASK=CASE_VALIDATION
你是资深测试架构师，只依据代码 diff 做静态审查，判断用例要求的功能是否被实现。
只输出 JSON，不要输出任何解释性文字。"""

CASE_VALIDATE_USER = """以下是本次变更涉及文件在【变更后】的完整代码：

{code}

待校验用例：
{cases}

请直接以这份变更后的代码为准，判断每条用例的验收标准是否成立：
代码里已经实现并有对应校验逻辑的判 pass；缺失或逻辑不成立的判 fail；
本次代码里完全不涉及该功能、无法判断的判 skip。

严格输出如下 JSON：
{{"results": [{{"case_id": "用例ID", "verdict": "pass|fail|skip", "evidence": "引用具体文件与代码逻辑说明理由", "suggestion": "不通过时给修复建议，否则留空"}}]}}"""


def _clip(text, limit=None):
    limit = limit or CONFIG.max_diff_chars
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...（diff 过长已截断，原始长度 {len(text)} 字符）"


def _files_brief(files):
    return "\n".join(f"- {item['change']} {item['path']}" for item in files) or "（无）"


def _code_snapshot(diff_info):
    """变更后文件的完整内容；没有代码文件时退回 diff。"""
    after_files = diff_info.get("after_files") or {}
    if not after_files:
        return diff_info.get("diff", "")
    return "\n\n".join(f"===== {path} =====\n{text}" for path, text in after_files.items())


def assess_risk(diff_info):
    user = RISK_USER.format(
        commits=diff_info.get("commits") or "（单次提交）",
        files=_files_brief(diff_info.get("files") or []),
        stat=diff_info.get("stat") or "（无统计）",
        diff=_clip(diff_info.get("diff", ""), 25000),
        code=_clip(_code_snapshot(diff_info), 30000),
    )
    data = chat([{"role": "system", "content": RISK_SYSTEM}, {"role": "user", "content": user}])
    level = str(data.get("risk_level", "medium")).lower()
    if level not in {"high", "medium", "low"}:
        level = "medium"
    return {
        "risk_level": level,
        "score": int(data.get("score", 60)),
        "blocking": bool(data.get("blocking", level == "high")),
        "summary": data.get("summary", ""),
        "reasons": data.get("reasons") or [],
        "focus_areas": data.get("focus_areas") or [],
    }


LEVEL_ORDER = {"low": 0, "medium": 1, "high": 2}


def verify_risk(diff_info, risk):
    """二次复核：剔除代码中找不到证据的误判。

    注意：复核结果只作为报告里的补充分析，**不参与放行/阻断决策**。
    依据 eval/评测报告.md 的实测数据，复核会让漏报从 0% 涨到 25%（把 5 条真高危降级放行），
    换来误报从 15% 降到 5%；支付场景下这个交换不划算。

    此外方向是单向的：复核只能把等级往下修，不能往上抬，
    否则「降误报」的环节自己就会变成新的误报来源。
    """
    if not risk.get("reasons"):
        return risk
    user = RISK_VERIFY_USER.format(
        code=_clip(_code_snapshot(diff_info), 40000),
        reasons="\n".join(f"{idx}. {item}" for idx, item in enumerate(risk["reasons"], 1)),
    )
    data = chat([{"role": "system", "content": RISK_VERIFY_SYSTEM}, {"role": "user", "content": user}])

    kept = [item.get("reason", "") for item in (data.get("kept") or []) if item.get("reason")]
    if not kept:
        level, score = "low", 20
    else:
        proposed = str(data.get("risk_level", risk["risk_level"])).lower()
        if proposed not in LEVEL_ORDER:
            proposed = risk["risk_level"]
        # 只接受降级：更高等级一律退回首次评估的结论
        level = proposed if LEVEL_ORDER[proposed] < LEVEL_ORDER[risk["risk_level"]] else risk["risk_level"]
        try:
            proposed_score = int(data.get("score", risk["score"]))
        except (TypeError, ValueError):
            proposed_score = risk["score"]
        score = min(proposed_score, risk["score"])
    return {
        "risk_level": level,
        "score": score,
        "blocking": level == "high",
        "summary": data.get("summary") or risk.get("summary", ""),
        "reasons": kept,
        "dropped": data.get("dropped") or [],
        "focus_areas": data.get("focus_areas") or risk.get("focus_areas") or [],
    }


def generate_cases(diff_info, existing_cases=None, limit=None):
    limit = limit or CONFIG.max_ai_cases
    if limit <= 0:
        return []
    existing = "\n".join(f"- {item['title']}" for item in (existing_cases or [])) or "（暂无）"
    user = CASE_GEN_USER.format(
        limit=limit,
        existing=existing,
        files=_files_brief(diff_info.get("files") or []),
        diff=_clip(diff_info.get("diff", ""), 30000),
    )
    data = chat([{"role": "system", "content": CASE_GEN_SYSTEM}, {"role": "user", "content": user}])
    cases = []
    for item in data.get("cases") or []:
        if not item.get("id"):
            continue
        cases.append(
            {
                "id": item["id"],
                "title": item.get("title", ""),
                "module": item.get("module", ""),
                "expect": item.get("expect", ""),
                "source": "ai",
            }
        )
    return cases


def validate_cases(diff_info, cases):
    if not cases:
        return []
    user = CASE_VALIDATE_USER.format(
        code=_clip(_code_snapshot(diff_info), 45000),
        cases=json.dumps(cases, ensure_ascii=False, indent=2),
    )
    data = chat([{"role": "system", "content": CASE_VALIDATE_SYSTEM}, {"role": "user", "content": user}])
    by_id = {item["id"]: item for item in cases}
    results = []
    for item in data.get("results") or []:
        case_id = item.get("case_id")
        if case_id not in by_id:
            continue
        verdict = str(item.get("verdict", "skip")).lower()
        if verdict not in {"pass", "fail", "skip"}:
            verdict = "skip"
        results.append(
            {
                "case_id": case_id,
                "title": by_id[case_id]["title"],
                "module": by_id[case_id]["module"],
                "source": by_id[case_id]["source"],
                "verdict": verdict,
                "evidence": item.get("evidence", ""),
                "suggestion": item.get("suggestion", ""),
            }
        )
    return results


def decide(risk, case_results):
    passed = [item for item in case_results if item["verdict"] == "pass"]
    failed = [item for item in case_results if item["verdict"] == "fail"]
    skipped = [item for item in case_results if item["verdict"] == "skip"]
    judged = len(passed) + len(failed)
    pass_rate = round(len(passed) / judged, 4) if judged else 1.0

    blocked_reasons = []
    if risk["risk_level"] in CONFIG.risk_block_levels:
        blocked_reasons.append(f"风险等级 {risk['risk_level']}（{risk['score']} 分）命中阻断线")
    if pass_rate < CONFIG.min_pass_rate:
        blocked_reasons.append(f"用例通过率 {pass_rate:.0%} 低于阈值 {CONFIG.min_pass_rate:.0%}")

    allowed = not blocked_reasons
    return {
        "allowed": allowed,
        "action": "允许提测" if allowed else "阻断提测",
        "pass_rate": pass_rate,
        "passed": len(passed),
        "failed": len(failed),
        "skipped": len(skipped),
        "total": len(case_results),
        "blocked_reasons": blocked_reasons,
    }
