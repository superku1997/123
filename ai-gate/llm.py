"""大模型调用封装：OpenAI 兼容协议，默认接 DeepSeek。

LLM_MOCK=1 时返回固定的结构化结果，用于无密钥环境下先跑通链路。
"""
import json
import os
import re
import shutil
import subprocess

import requests

from config import CONFIG


class LLMError(RuntimeError):
    pass


class _Truncated(LLMError):
    """输出被截断或结构不完整（finish_reason=length / JSON 解析失败），重试通常能恢复。"""


_RETRY_HINT = (
    "\n\n【输出约束】只输出一个 JSON 对象，不要解释、不要代码块、不要 markdown；"
    "reasons 与 focus_areas 合计不超过 6 条，每条不超过 40 字，确保 JSON 完整闭合。"
)


def chat(messages, temperature=0.1, max_tokens=None):
    if CONFIG.llm_mock:
        return _mock(messages)
    if CONFIG.llm_provider == "cli":
        return _chat_cli(messages)
    if not CONFIG.llm_api_key:
        raise LLMError("未配置 LLM_API_KEY，请在 .env 中填写后重启服务")
    return _chat_api_with_retry(messages, temperature, max_tokens)


def _chat_api_with_retry(messages, temperature, max_tokens):
    """失败只重试一次：输出被截断大多是因为理由写太长吃满额度。

    重试时追加输出约束并把额度抬高一半，仍然失败才向上抛，避免无声无息地多烧额度。
    """
    last = None
    for attempt in (1, 2):
        try:
            return _chat_api(messages, temperature, max_tokens)
        except _Truncated as exc:
            last = exc
            if attempt == 2:
                break
            messages = _with_retry_hint(messages)
            base = max_tokens or CONFIG.llm_max_tokens
            max_tokens = int(base * 1.5)
    raise LLMError(f"大模型连续两次返回不完整结果：{last}")


def _with_retry_hint(messages):
    """把重试提示追加到最后一条 user 消息，保持 system + user 的结构不变。"""
    out = [dict(item) for item in messages]
    for item in reversed(out):
        if item.get("role") == "user":
            item["content"] = f"{item.get('content', '')}{_RETRY_HINT}"
            break
    return out


def _chat_api(messages, temperature, max_tokens):
    payload = {
        "model": CONFIG.llm_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens or CONFIG.llm_max_tokens,
        "response_format": {"type": "json_object"},
    }
    url = CONFIG.llm_base_url.rstrip("/") + "/chat/completions"
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {CONFIG.llm_api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=CONFIG.llm_timeout,
    )
    if resp.status_code != 200:
        raise LLMError(f"大模型接口返回 {resp.status_code}：{resp.text[:300]}")
    choice = resp.json()["choices"][0]
    message = choice.get("message") or {}
    content = message.get("content") or ""
    finish = choice.get("finish_reason") or "unknown"
    if not content.strip():
        reasoning = len(message.get("reasoning_content") or "")
        raise LLMError(
            f"大模型返回空内容（finish_reason={finish}，推理片段 {reasoning} 字，"
            f"max_tokens={CONFIG.llm_max_tokens}）。推理型模型常见于思考过程吃满额度："
            f"调大 LLM_MAX_TOKENS 或改用非推理模型"
        )
    if finish == "length":
        raise _Truncated(f"输出被截断（finish_reason=length），内容开头：{content[:120]}")
    try:
        return _parse_json(content)
    except LLMError as exc:
        # 结构不完整同样属于可重试：多半是理由写太长被截断，重试时会给更严的输出约束
        raise _Truncated(str(exc)) from exc


def _chat_cli(messages):
    """通过本机 Claude Code 命令行（claude -p）完成一次推理。

    走 CLI 时 temperature / max_tokens 由 Claude Code 自己控制，这里不传。
    """
    system = "\n".join(m["content"] for m in messages if m.get("role") == "system").strip()
    user = "\n\n".join(m["content"] for m in messages if m.get("role") == "user").strip()
    prompt = f"{system}\n\n{user}".strip() if system else user

    exe = CONFIG.claude_cmd or shutil.which("claude") or "claude"
    lower = exe.lower()
    if os.name == "nt" and lower.endswith((".cmd", ".bat")):
        cmd = ["cmd", "/c", exe, "-p", "--output-format", "json"]
    elif lower.endswith(".ps1"):
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", exe, "-p", "--output-format", "json"]
    else:
        cmd = [exe, "-p", "--output-format", "json"]

    proc = subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=CONFIG.claude_timeout,
    )
    if proc.returncode != 0:
        raise LLMError(f"Claude Code 调用失败（退出码 {proc.returncode}）：{(proc.stderr or proc.stdout)[:300]}")

    payload = _last_json(proc.stdout)
    if payload is None:
        raise LLMError(f"Claude Code 返回无法解析：{proc.stdout[:300]}")
    if payload.get("is_error"):
        raise LLMError(f"Claude Code 返回错误：{str(payload.get('result'))[:300]}")
    return _parse_json(payload.get("result", ""))


def _last_json(text):
    """从输出里取最后一个 JSON 对象（stdout 可能混有提示行）。"""
    for line in reversed([item.strip() for item in (text or "").splitlines() if item.strip()]):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def _parse_json(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.lower().startswith("json"):
            text = text[4:]
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        # 模型偶尔会在一个完整 JSON 后面继续输出（第二份 JSON、解释文字等），
        # 表现为 Extra data。此时第一个对象是合法的，取它、忽略尾部内容。
        start = text.find("{")
        if start != -1:
            try:
                data, _ = json.JSONDecoder().raw_decode(text[start:])
                return data
            except json.JSONDecodeError:
                pass
        raise LLMError(f"大模型返回不是合法 JSON：{text[:300]}") from exc


def _mock(messages):
    system = " ".join(m.get("content", "") for m in messages if m.get("role") == "system")
    user = " ".join(m.get("content", "") for m in messages if m.get("role") == "user")

    if "TASK=RISK_ASSESSMENT" in system:
        return {
            "risk_level": "high",
            "score": 86,
            "blocking": True,
            "summary": "本次变更涉及支付金额校验与回调幂等，判定为高风险（mock 结果）",
            "reasons": [
                "order_service.py 下单金额校验被删除，可能出现负数/超限金额入账",
                "order_service.py 查询 SQL 改为字符串拼接，存在注入风险",
                "pay_notify 幂等分支被移除，重复回调会重复处理",
                "config.py 硬编码渠道密钥，属于敏感信息泄漏",
            ],
            "focus_areas": ["下单金额边界", "回调重复推送", "退款金额累计"],
        }

    if "TASK=RISK_VERIFY" in system:
        return {
            "kept": [{"reason": "order_service.py 下单金额校验缺失", "evidence": "create_order"}],
            "dropped": ["mock：其余条目缺少代码证据"],
            "risk_level": "high",
            "score": 86,
            "summary": "复核后仍存在阻断级风险（mock 结果）",
            "focus_areas": ["下单金额边界"],
        }

    if "TASK=CASE_GENERATION" in system:
        return {
            "cases": [
                {
                    "id": "AI-001",
                    "title": "下单金额为负数",
                    "module": "下单",
                    "expect": "接口返回参数错误，不生成订单",
                },
                {
                    "id": "AI-002",
                    "title": "同一支付单重复回调",
                    "module": "回调",
                    "expect": "订单只处理一次，重复回调仍返回 success",
                },
            ]
        }

    if "TASK=CASE_VALIDATION" in system:
        ids = re.findall(r'"id":\s*"([^"]+)"', user)
        if not ids:
            ids = re.findall(r'"case_id":\s*"([^"]+)"', user)
        results = []
        for case_id in ids:
            failed = case_id in ("TC-PAY-001", "TC-PAY-003", "TC-PAY-005")
            results.append(
                {
                    "case_id": case_id,
                    "verdict": "fail" if failed else "pass",
                    "evidence": "order_service.py 对应校验逻辑缺失（mock 判定）" if failed else "变更未破坏该用例要求（mock 判定）",
                    "suggestion": "补回校验逻辑并补充边界用例" if failed else "",
                }
            )
        return {"results": results}

    return {}
