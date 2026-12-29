"""审查核心逻辑单测：不调模型、不碰网络、不依赖 .env。

覆盖三类最容易改坏的地方：
1. decide() 的阻断条件（风险等级、用例通过率）
2. verify_risk() 的单向性（只能降级，不能升级）
3. 评测统计的混淆矩阵与分母为 0 的处理
4. 任务索引的重启语义（排队不丢、执行中标中断）

用法：python ai-gate/tests/test_core.py
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))
os.environ.setdefault("LLM_MOCK", "1")

import llm  # noqa: E402
import reviewer  # noqa: E402
import run_eval  # noqa: E402


def _diff_info():
    return {"after_files": {"order_service.py": "class A: pass"}, "diff": "+ pass"}


def _cases(*verdicts):
    return [{"case_id": f"T{idx}", "verdict": item, "title": "t", "module": "m", "source": "pre"} for idx, item in enumerate(verdicts)]


class DecideTest(unittest.TestCase):
    def test_high_risk_blocks(self):
        result = reviewer.decide({"risk_level": "high", "score": 90}, _cases("pass"))
        self.assertFalse(result["allowed"])
        self.assertIn("风险等级", result["blocked_reasons"][0])

    def test_low_risk_all_pass_allows(self):
        result = reviewer.decide({"risk_level": "low", "score": 10}, _cases("pass", "pass"))
        self.assertTrue(result["allowed"])
        self.assertEqual(result["pass_rate"], 1.0)

    def test_low_pass_rate_blocks(self):
        # 通过率 0 必然低于任何合理阈值，避免测试依赖具体配置值
        result = reviewer.decide({"risk_level": "low", "score": 10}, _cases("fail", "fail"))
        self.assertFalse(result["allowed"])
        self.assertTrue(any("通过率" in item for item in result["blocked_reasons"]))

    def test_skipped_cases_not_counted(self):
        result = reviewer.decide({"risk_level": "low", "score": 10}, _cases("pass", "skip"))
        self.assertEqual(result["pass_rate"], 1.0)
        self.assertEqual(result["skipped"], 1)


class VerifyDirectionTest(unittest.TestCase):
    def _risk(self, level="high", score=80):
        return {"risk_level": level, "score": score, "reasons": ["下单金额校验缺失"], "focus_areas": []}

    def test_cannot_upgrade(self):
        """首评判 low 时，复核就算喊 high 也不能抬上去。"""
        original = reviewer.chat
        reviewer.chat = lambda messages, **kwargs: {"kept": [{"reason": "x"}], "risk_level": "high", "score": 95}
        try:
            result = reviewer.verify_risk(_diff_info(), self._risk("low", 10))
        finally:
            reviewer.chat = original
        self.assertEqual(result["risk_level"], "low")
        self.assertLessEqual(result["score"], 10)

    def test_can_downgrade(self):
        original = reviewer.chat
        reviewer.chat = lambda messages, **kwargs: {"kept": [{"reason": "x"}], "risk_level": "medium", "score": 50}
        try:
            result = reviewer.verify_risk(_diff_info(), self._risk("high", 80))
        finally:
            reviewer.chat = original
        self.assertEqual(result["risk_level"], "medium")
        self.assertFalse(result["blocking"])

    def test_empty_kept_falls_to_low(self):
        original = reviewer.chat
        reviewer.chat = lambda messages, **kwargs: {"kept": [], "dropped": ["无证据"], "risk_level": "high"}
        try:
            result = reviewer.verify_risk(_diff_info(), self._risk("high", 80))
        finally:
            reviewer.chat = original
        self.assertEqual(result["risk_level"], "low")
        self.assertEqual(result["score"], 20)


class MetricsTest(unittest.TestCase):
    def test_perfect_confusion(self):
        data = run_eval.metrics({"tp": 20, "fp": 0, "tn": 20, "fn": 0})
        self.assertEqual(data["f1"], 1.0)
        self.assertEqual(data["miss_rate"], 0.0)
        self.assertEqual(data["false_alarm_rate"], 0.0)

    def test_undefined_denominator_is_none(self):
        # 只有高危样本时，误报率没有分母，必须是 None 而不是 0%
        data = run_eval.metrics({"tp": 5, "fp": 0, "tn": 0, "fn": 0})
        self.assertIsNone(data["false_alarm_rate"])
        self.assertEqual(run_eval._fmt_pct(None), "—")

    def test_confusion_ignores_pending_and_error(self):
        rows = [
            {"label": "high", "assess": {"risk_level": "high"}},
            {"label": "high", "assess": {"risk_level": "low"}, "pending": "无缓存"},
            {"label": "normal", "assess": {"risk_level": "high"}, "error": "boom"},
        ]
        self.assertEqual(run_eval.confusion(rows, "assess"), {"tp": 1, "fp": 0, "tn": 0, "fn": 0})


class ParseJsonTest(unittest.TestCase):
    def test_trailing_text_is_ignored(self):
        data = llm._parse_json('{"a": 1}\n以上是结果')
        self.assertEqual(data, {"a": 1})

    def test_code_fence_is_stripped(self):
        data = llm._parse_json('```json\n{"a": 2}\n```')
        self.assertEqual(data, {"a": 2})

    def test_truncated_raises(self):
        with self.assertRaises(llm.LLMError):
            llm._parse_json('{"a": 1, "b": [1, 2')


class MutationDatasetTest(unittest.TestCase):
    def test_all_mutations_are_valid_python(self):
        """每条变异必须是合法 Python，否则样本本身就不成立。"""
        import ast

        import mutations

        base = (ROOT / "demo-app" / "order_service.py").read_text(encoding="utf-8")
        for spec in mutations.HIGH + mutations.NORMAL + mutations.HOLDOUT:
            after = mutations.apply_mutation(base, spec)
            ast.parse(after)
            self.assertNotEqual(after, base, f"{spec['id']} 变异后与基线一致")

    def test_label_balance(self):
        import mutations

        self.assertEqual(len(mutations.HIGH), 20)
        self.assertEqual(len(mutations.NORMAL), 20)

    def test_holdout_is_independent(self):
        """留出集必须自成一集：数量固定、金标均衡、编号与样本内不重叠。"""
        import mutations

        holdout_ids = {spec["id"] for spec in mutations.HOLDOUT}
        sample_ids = {spec["id"] for spec in mutations.HIGH + mutations.NORMAL}
        self.assertEqual(len(mutations.HOLDOUT), 20)
        self.assertEqual(len(holdout_ids), 20)
        self.assertFalse(holdout_ids & sample_ids, "留出集编号与样本内重复")
        high = sum(1 for spec in mutations.HOLDOUT if spec["label"] == "high")
        self.assertEqual(high, 10)
        self.assertEqual(len(mutations.HOLDOUT) - high, 10)


class TaskPersistenceTest(unittest.TestCase):
    """重启语义：排队中的任务必须保留，执行中的必须标中断并留给人工重试。"""

    def setUp(self):
        import tasks

        self.tasks = tasks
        self._old_dir = tasks.CONFIG.report_dir
        self._saved = dict(tasks.TASKS)
        self._saved_interrupted = list(tasks.INTERRUPTED)
        self._tmp = tempfile.TemporaryDirectory()
        tasks.CONFIG.report_dir = Path(self._tmp.name)
        tasks.TASKS.clear()
        tasks.INTERRUPTED.clear()

    def tearDown(self):
        self.tasks.CONFIG.report_dir = self._old_dir
        self.tasks.TASKS.clear()
        self.tasks.TASKS.update(self._saved)
        self.tasks.INTERRUPTED[:] = self._saved_interrupted
        self._tmp.cleanup()

    def _write_index(self, rows):
        (Path(self._tmp.name) / "tasks.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    def test_pending_survives_restart(self):
        self._write_index(
            [
                {"id": "R1", "state": "pending", "created_at": "2026-12-29 10:00:00"},
                {
                    "id": "R2",
                    "state": "running",
                    "created_at": "2026-12-29 09:00:00",
                    "pr": {"repo_full_name": "demo/repo", "head_sha": "abc"},
                },
                {"id": "R3", "state": "success", "created_at": "2026-12-29 08:00:00"},
            ]
        )
        self.tasks._load()
        # 排队中的任务重启后仍是 pending，才能被重新入队
        self.assertEqual(self.tasks.get("R1")["state"], "pending")
        self.assertEqual([item["id"] for item in self.tasks.pending_tasks()], ["R1"])
        # 执行中的任务已经产生副作用，不能自动续跑
        self.assertEqual(self.tasks.get("R2")["state"], "failed")
        self.assertEqual(self.tasks.get("R2")["stage"], "中断")
        self.assertEqual(self.tasks.INTERRUPTED, ["R2"])
        self.assertEqual(self.tasks.get("R3")["state"], "success")

    def test_find_by_pr_reads_persisted_index(self):
        """去重必须查落盘索引，否则重启后同一 PR 会被重复审查、重复烧额度。"""
        self._write_index(
            [
                {
                    "id": "R9",
                    "state": "success",
                    "created_at": "2026-12-29 10:00:00",
                    "pr": {"repo_full_name": "demo/repo", "head_sha": "abc"},
                }
            ]
        )
        self.tasks._load()
        self.assertEqual(self.tasks.find_by_pr("demo/repo", "abc")["id"], "R9")
        self.assertIsNone(self.tasks.find_by_pr("demo/repo", "def"))
        self.assertIsNone(self.tasks.find_by_pr("other/repo", "abc"))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
