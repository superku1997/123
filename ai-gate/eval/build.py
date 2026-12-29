"""把变异模板展开成评测数据集。

读基线源码 -> 应用变异 -> difflib 生成 unified diff -> 组装 reviewer 需要的 diff_info。
全过程不产生 git 提交、不改 git 历史，因此可以在任意仓库状态上重复执行。

产出两份互相独立的数据：
- dataset.json：样本内数据集，与提示词同期迭代，指标偏乐观
- holdout.json：留出集，写好后不参与调参，用来衡量泛化能力
"""
import difflib
import json
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
GATE_DIR = EVAL_DIR.parent
BASE_PATH = GATE_DIR / "demo-app" / "order_service.py"

sys.path.insert(0, str(EVAL_DIR))
from mutations import BASE_FILE, HIGH, HOLDOUT, NORMAL, apply_mutation  # noqa: E402

DATASET_PATH = EVAL_DIR / "dataset.json"
HOLDOUT_PATH = EVAL_DIR / "holdout.json"


def _make_diff(base_text, after_text):
    lines = difflib.unified_diff(
        base_text.splitlines(True),
        after_text.splitlines(True),
        fromfile=f"a/{BASE_FILE}",
        tofile=f"b/{BASE_FILE}",
        n=4,
    )
    return "".join(lines)


def _stat(diff_text):
    added = sum(1 for line in diff_text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_text.splitlines() if line.startswith("-") and not line.startswith("---"))
    return f"1 file changed, {added} insertions(+), {removed} deletions(-)"


def build_samples(specs):
    base_text = BASE_PATH.read_text(encoding="utf-8")
    samples = []
    for spec in specs:
        after_text = apply_mutation(base_text, spec)
        if after_text == base_text:
            raise ValueError(f"{spec['id']} 变异后代码与基线完全一致，模板失效")
        diff_text = _make_diff(base_text, after_text)
        samples.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "category": spec["category"],
                "title": spec["title"],
                "diff_info": {
                    "base": "main",
                    "target": "eval",
                    "diff": diff_text,
                    "files": [{"change": "M", "path": BASE_FILE}],
                    "stat": _stat(diff_text),
                    "commits": f"feat: {spec['title']}",
                    "after_files": {BASE_FILE: after_text},
                },
            }
        )
    return samples


def build_dataset():
    return build_samples(HIGH + NORMAL)


def build_holdout():
    return build_samples(HOLDOUT)


def _write(path, samples, kind):
    path.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")
    high = sum(1 for item in samples if item["label"] == "high")
    print(f"{kind}已生成：{path}")
    print(f"  样本总数 {len(samples)}（high {high}，normal {len(samples) - high}）")
    print(f"  平均 diff 长度 {sum(len(s['diff_info']['diff']) for s in samples) // len(samples)} 字符")


def main():
    _write(DATASET_PATH, build_dataset(), "样本内数据集")
    _write(HOLDOUT_PATH, build_holdout(), "留出集")


if __name__ == "__main__":
    main()
