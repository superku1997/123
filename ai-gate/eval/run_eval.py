"""AI 审查准确率评测。

流程：读数据集（带金标的样本）-> 串行调用 assess_risk -> verify_risk
-> 统计复核前后的混淆矩阵、漏报/误报、P/R/F1、耗时，输出结果 JSON 与评测报告。

两套数据互相独立：
- dataset（默认）：样本内数据集，与提示词同期迭代，指标偏乐观
- holdout：留出集，写好后不参与调参，用来衡量泛化能力

用法：
    python build.py                          # 先生成两套数据集
    python run_eval.py --mock                # 无密钥时只验证管道
    python run_eval.py                       # 真实调用模型（消耗额度）
    python run_eval.py --limit 5             # 先跑 5 条试水
    python run_eval.py --dataset holdout     # 跑留出集
"""
import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
GATE_DIR = EVAL_DIR.parent
CACHE_DIR = EVAL_DIR / "cache"

# 数据集 -> (样本文件, 结果文件, 默认报告文件名)
DATASETS = {
    "dataset": ("dataset.json", "results.json", "评测报告.md"),
    "holdout": ("holdout.json", "results_holdout.json", "留出集报告.md"),
}

# 缓存隔离维度：换模型、换 mock 状态都必须重跑，否则统计到的是旧结果
TAG = ""


def parse_args():
    parser = argparse.ArgumentParser(description="AI 审查准确率评测")
    parser.add_argument(
        "--dataset",
        choices=sorted(DATASETS),
        default="dataset",
        help="dataset=样本内数据集（默认），holdout=未参与调参的留出集",
    )
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条样本")
    parser.add_argument("--only", choices=["high", "normal"], default=None, help="只跑某一类金标样本")
    parser.add_argument("--cached-only", action="store_true", help="只用已有缓存出报告，缺结果的样本跳过，不调用模型")
    parser.add_argument("--ids", default="", help="只跑指定样本，逗号分隔，例如 N-13,H-01")
    parser.add_argument("--mock", action="store_true", help="强制 LLM_MOCK=1，只验证管道")
    parser.add_argument("--refresh", action="store_true", help="忽略并覆盖缓存，强制重跑")
    parser.add_argument("--no-cache", action="store_true", help="完全不使用缓存")
    parser.add_argument("--report", default=None, help="报告文件名，默认按数据集选择")
    return parser.parse_args()


def _cache_key(stage, sample):
    raw = f"{TAG}|{stage}|{sample['id']}|{sample['diff_info']['diff']}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def run_stage(stage, sample, reviewer, use_cache, refresh, assess=None, cached_only=False):
    """跑一次模型调用，命中缓存则直接复用。返回 (结果, 耗时秒, 是否命中缓存)。

    cached_only 模式下缓存缺失直接返回 None：用于把历史各轮的结果合并成一份报告，不再调模型。
    """
    path = CACHE_DIR / f"{_cache_key(stage, sample)}.json"
    if use_cache and not refresh and path.exists():
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload["result"], payload.get("elapsed", 0.0), True
    if cached_only:
        return None, 0.0, False

    started = time.perf_counter()
    if stage == "assess":
        result = reviewer.assess_risk(sample["diff_info"])
    else:
        result = reviewer.verify_risk(sample["diff_info"], assess)
    elapsed = round(time.perf_counter() - started, 2)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"result": result, "elapsed": elapsed}, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, elapsed, False


def confusion(rows, field):
    tp = fp = tn = fn = 0
    for row in rows:
        if row.get("error") or row.get("pending"):
            continue
        predicted = row[field]["risk_level"]
        actual = row["label"]
        if actual == "high":
            if predicted == "high":
                tp += 1
            else:
                fn += 1
        elif predicted == "high":
            fp += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn}


def _ratio(numerator, denominator):
    """分母为 0 时返回 None：没有对应样本时指标无定义，不能记成 0%。"""
    return round(numerator / denominator, 4) if denominator else None


def metrics(cell):
    tp, fp, tn, fn = cell["tp"], cell["fp"], cell["tn"], cell["fn"]
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    if precision is None or recall is None or precision + recall == 0:
        f1 = None
    else:
        f1 = round(2 * precision * recall / (precision + recall), 4)
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "miss_rate": _ratio(fn, fn + tp),
        "false_alarm_rate": _ratio(fp, fp + tn),
    }


def _fmt_pct(value):
    return "—" if value is None else f"{value * 100:.1f}%"


def load_summary(dataset):
    """读另一套数据集的历史结果概要，用于并列对照；缺失时返回 None。"""
    _, result_file, _ = DATASETS[dataset]
    path = EVAL_DIR / result_file
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("summary")
    except (OSError, ValueError):
        return None


def _fmt_f1(value):
    return "—" if value is None else f"{value:.3f}"


def build_report(rows, summary):
    from config import CONFIG, now_str

    is_holdout = summary.get("dataset") == "holdout"
    lines = []
    lines.append("# AI 审查准确率评测报告（留出集）" if is_holdout else "# AI 审查准确率评测报告")
    lines.append("")
    lines.append(f"- 生成时间：{now_str()}")
    lines.append(f"- 数据集：`{summary.get('dataset', 'dataset')}`")
    lines.append(f"- 样本数：{summary['total']}（high {summary['high_total']}，normal {summary['normal_total']}）")
    lines.append(f"- 模型：`{CONFIG.llm_model}`（provider={CONFIG.llm_provider}）")
    lines.append(f"- 判定口径：`risk_level == high` 视为「阻断」，其余视为「放行」")
    lines.append("")
    lines.append(
        "生产链路以 `assess_risk`（首次评估）作为阻断依据，`verify_risk`（复核）只输出参考意见；"
        "下表同时给出两个阶段的指标，用于量化复核的收益与代价。"
    )
    lines.append("")

    if CONFIG.llm_mock:
        lines.append("> **注意：本次为 mock 模式（LLM_MOCK=1）。**")
        lines.append("> mock 对所有输入固定返回 high，因此误报率必然接近 100%。")
        lines.append("> 本节数据只能证明评测管道与统计逻辑可用，**不代表模型真实能力**。")
        lines.append("> 需要真实数据时去掉 `--mock`，并确保 `.env` 中已配置好模型厂商与密钥。")
        lines.append("")

    lines.append("## 一、样本构成")
    lines.append("")
    lines.append("样本由 `mutations.py` 对 `demo-app/order_service.py` 做确定性文本变异生成，")
    lines.append("不产生任何 git 提交，因此可在任意仓库状态下重复复现。")
    lines.append("")
    if is_holdout:
        lines.append(
            "> **口径说明**：本组是留出集（`mutations.py` 里的 `HOLDOUT`），"
            "在提示词定稿时已写好，之后未再依据其表现调整提示词。"
            "它衡量的是模型对「没见过的改动」的泛化能力，数字低于样本内结果是正常的。"
        )
    else:
        lines.append(
            "> **口径提醒**：本数据集的样本与审查提示词是同一轮迭代出来的，指标偏乐观，属于样本内结果。"
            "对外引用时应以 `--dataset holdout` 的留出集结果为准，否则 100% 不能说明泛化能力。"
        )
    lines.append("")
    grouped = {}
    for row in rows:
        grouped.setdefault((row["label"], row["category"]), []).append(row["id"])
    lines.append("| 金标 | 风险类别 | 样本编号 |")
    lines.append("| --- | --- | --- |")
    for (label, category), ids in grouped.items():
        lines.append(f"| {label} | {category} | {', '.join(ids)} |")
    lines.append("")
    if summary.get("pending_total"):
        pending_ids = ", ".join(row["id"] for row in rows if row.get("pending"))
        lines.append(
            f"> 已完成评测 {summary['evaluated']} 条，另有 {summary['pending_total']} 条无缓存结果未纳入统计：{pending_ids}。"
        )
        lines.append("")

    lines.append("## 二、核心指标")
    lines.append("")
    lines.append("| 阶段 | 精确率 | 召回率 | F1 | 漏报率 | 误报率 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for stage_name, key in (("首次评估（assess_risk）", "assess"), ("复核后（verify_risk）", "verify")):
        item = summary[key]
        lines.append(
            f"| {stage_name} | {_fmt_pct(item['precision'])} | "
            f"{_fmt_pct(item['recall'])} | {_fmt_f1(item['f1'])} | {_fmt_pct(item['miss_rate'])} | "
            f"{_fmt_pct(item['false_alarm_rate'])} |"
        )
    lines.append("")
    lines.append(
        "漏报率 = 有缺陷却放行（= 1 - 召回率）；误报率 = 无缺陷却阻断（影响研发效率）。"
        "支付场景优先压低漏报率，误报用人工复核消化。"
    )
    if any(summary[key][name] is None for key in ("assess", "verify") for name in ("precision", "recall", "miss_rate", "false_alarm_rate")):
        lines.append("")
        lines.append("注：本轮样本只覆盖了单一金标类别，对应分母为 0 的指标用「—」表示，**不能当成 0% 读**。")
    lines.append("")

    lines.append("## 三、混淆矩阵")
    lines.append("")
    lines.append("| 阶段 | 真阳性 TP | 假阴性 FN（漏报） | 假阳性 FP（误报） | 真阴性 TN |")
    lines.append("| --- | --- | --- | --- | --- |")
    for stage_name, key in (("assess_risk", "assess"), ("verify_risk", "verify")):
        cell = summary[f"{key}_confusion"]
        lines.append(f"| {stage_name} | {cell['tp']} | {cell['fn']} | {cell['fp']} | {cell['tn']} |")
    lines.append("")

    def detail(title, predicate, level_key, note):
        misses = [row for row in rows if not row.get("error") and not row.get("pending") and predicate(row)]
        lines.append(f"## {title}")
        lines.append("")
        if not misses:
            lines.append(f"无。{note}")
            lines.append("")
            return
        lines.append(f"共 {len(misses)} 条：")
        lines.append("")
        lines.append("| 样本 | 类别 | 变更说明 | 模型判定 | 分数 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in misses:
            pred = row[level_key]
            lines.append(
                f"| {row['id']} | {row['category']} | {row['title']} | {pred['risk_level']} | {pred['score']} |"
            )
        lines.append("")

    detail(
        "四、复核降级样本（不参与决策，仅作参考）",
        lambda row: row["label"] == "high"
        and row["assess"]["risk_level"] == "high"
        and row["verify"]["risk_level"] != "high",
        "verify",
        "复核没有把任何已被拦住的高危样本降级。",
    )
    detail(
        "五、首评漏报明细（高危样本被判为非阻断）",
        lambda row: row["label"] == "high" and row["assess"]["risk_level"] != "high",
        "assess",
        "没有高危样本被放过。",
    )
    detail(
        "六、误报明细（首评判为阻断的正常样本）",
        lambda row: row["label"] == "normal" and row["assess"]["risk_level"] == "high",
        "assess",
        "没有正常样本被误拦。",
    )

    lines.append("## 七、耗时与成本")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 平均首次评估耗时 | {summary['avg_assess_seconds']:.2f} 秒 |")
    lines.append(f"| 平均复核耗时 | {summary['avg_verify_seconds']:.2f} 秒 |")
    lines.append(f"| 预估输入 token 总量 | 约 {summary['est_input_tokens']}（按 3 字符/token 粗估） |")
    lines.append("")

    lines.append("## 八、复现方式")
    lines.append("")
    lines.append("```bash")
    lines.append("cd ai-gate/eval")
    lines.append("python build.py                        # 生成样本内 40 条 + 留出集 20 条（不产生 git 提交）")
    lines.append("python run_eval.py --mock              # 先验证管道，不消耗额度")
    lines.append("python run_eval.py                     # 样本内：真实调用模型")
    lines.append("python run_eval.py --dataset holdout   # 留出集：真实调用模型")
    lines.append("```")
    lines.append("")

    other_name = "holdout" if summary.get("dataset") == "dataset" else "dataset"
    other = load_summary(other_name)
    if other and other.get("evaluated") and other.get("mock") == summary.get("mock"):
        labels = {"dataset": "样本内", "holdout": "留出集"}
        lines.append("## 九、泛化对照（样本内 vs 留出集）")
        lines.append("")
        lines.append("| 数据集 | 样本 | 阶段 | 精确率 | 召回率 | F1 | 漏报率 | 误报率 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for name, item in ((summary.get("dataset"), summary), (other_name, other)):
            for stage_name, key in (("首评", "assess"), ("复核后", "verify")):
                cell = item[key]
                lines.append(
                    f"| {labels.get(name, name)} | {item['evaluated']} | {stage_name} | "
                    f"{_fmt_pct(cell['precision'])} | {_fmt_pct(cell['recall'])} | {_fmt_f1(cell['f1'])} | "
                    f"{_fmt_pct(cell['miss_rate'])} | {_fmt_pct(cell['false_alarm_rate'])} |"
                )
        lines.append("")
        lines.append(
            "留出集是提示词定稿后才动用的独立样本，与样本内的差距就是过拟合程度："
            "样本内接近满分、留出集明显下降，说明对外只能引用留出集的数字。"
        )
        lines.append("")

    lines.append("## 附：提示词迭代记录（历史测量值，首评口径）")
    lines.append("")
    lines.append("| 版本 | 提示词变更 | 漏报率 | 误报率 | F1 |")
    lines.append("| --- | --- | --- | --- | --- |")
    lines.append("| v1 | 原始：只看变更后是否仍有风险 | 0% | 15% | 0.930 |")
    lines.append("| v2 | 补等价改写细则，并加「拿不准判 medium」 | 5% | 10% | 0.927 |")
    lines.append("| v3 | 改成风险域兜底清单 | 0% | 25% | 0.889 |")
    lines.append("| v4 | 增加改动方向约束（删校验 vs 补校验） | 0% | 0% | 1.000 |")
    lines.append("")
    lines.append(
        "v2 的漏报来自「拿不准判 medium」被读成可以放过明显缺陷（允许负数退款）；"
        "v3 的误报来自只说了哪些缺陷判 high、没说改动方向，模型把「补上幂等/换强签名」也当成高危。"
    )
    lines.append("")

    errors = [row for row in rows if row.get("error")]
    if errors:
        lines.append("## 附录：执行异常")
        lines.append("")
        for row in errors:
            lines.append(f"- {row['id']}：{row['error']}")
        lines.append("")
    return "\n".join(lines)


def main():
    global TAG
    args = parse_args()
    if args.mock:
        os.environ["LLM_MOCK"] = "1"
    # 必须在 import config 之前改环境变量，config 在导入时读配置
    sys.path.insert(0, str(GATE_DIR))
    sys.path.insert(0, str(EVAL_DIR))

    import reviewer
    from config import CONFIG

    sample_file, result_file, default_report = DATASETS[args.dataset]
    dataset_path = EVAL_DIR / sample_file
    results_path = EVAL_DIR / result_file
    report_name = args.report or default_report

    if not dataset_path.exists():
        raise SystemExit(f"未找到 {sample_file}，请先执行 python build.py")

    samples = json.loads(dataset_path.read_text(encoding="utf-8"))
    if args.only:
        samples = [item for item in samples if item["label"] == args.only]
    if args.ids:
        wanted = {item.strip().upper() for item in args.ids.split(",") if item.strip()}
        samples = [item for item in samples if item["id"].upper() in wanted]
    if args.limit:
        samples = samples[: args.limit]

    use_cache = not args.no_cache
    TAG = f"{CONFIG.llm_provider}|{CONFIG.llm_model}|mock={CONFIG.llm_mock}"
    print(f"样本 {len(samples)} 条，模型 {CONFIG.llm_model}，mock={CONFIG.llm_mock}，缓存={'开' if use_cache else '关'}")

    rows = []
    for index, sample in enumerate(samples, 1):
        row = {key: sample[key] for key in ("id", "label", "category", "title")}
        try:
            assess, assess_cost, hit_a = run_stage(
                "assess", sample, reviewer, use_cache, args.refresh, cached_only=args.cached_only
            )
            if assess is None:
                row["pending"] = "无缓存结果，本轮未评测"
                rows.append(row)
                print(f"[{index:02d}/{len(samples)}] {row['id']} 跳过（无缓存结果）")
                continue
            row["assess"] = assess
            row["assess_seconds"] = assess_cost
            row["cached_assess"] = hit_a
            verify, verify_cost, hit_v = run_stage("verify", sample, reviewer, use_cache, args.refresh, assess)
            if verify is None:
                row["pending"] = "无复核缓存结果，本轮未评测"
                rows.append(row)
                print(f"[{index:02d}/{len(samples)}] {row['id']} 跳过（无复核缓存结果）")
                continue
            row["verify"] = verify
            row["verify_seconds"] = verify_cost
            row["cached_verify"] = hit_v
        except Exception as exc:  # 单条失败不影响整体统计
            row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)

        if row.get("error"):
            print(f"[{index:02d}/{len(samples)}] {row['id']} 失败：{row['error']}")
        else:
            print(
                f"[{index:02d}/{len(samples)}] {row['id']} 金标={row['label']:<6} "
                f"首评={row['assess']['risk_level']:<6} 复核={row['verify']['risk_level']:<6} "
                f"{row['assess_seconds'] + row['verify_seconds']:.2f}s"
            )

    assess_cell = confusion(rows, "assess")
    verify_cell = confusion(rows, "verify")
    done = [row for row in rows if not row.get("error") and not row.get("pending")]
    assess_total = round(sum(row["assess_seconds"] for row in done), 2)
    verify_total = round(sum(row["verify_seconds"] for row in done), 2)
    est_chars = 0
    for row in done:
        sample = next(item for item in samples if item["id"] == row["id"])
        code = sum(len(text) for text in sample["diff_info"]["after_files"].values())
        est_chars += len(sample["diff_info"]["diff"]) + code * 2

    summary = {
        "dataset": args.dataset,
        "total": len(rows),
        "evaluated": len(done),
        "pending_total": sum(1 for row in rows if row.get("pending")),
        "high_total": sum(1 for row in rows if row["label"] == "high"),
        "normal_total": sum(1 for row in rows if row["label"] == "normal"),
        "assess_confusion": assess_cell,
        "verify_confusion": verify_cell,
        "assess": metrics(assess_cell),
        "verify": metrics(verify_cell),
        "avg_assess_seconds": round(assess_total / len(done), 2) if done else 0.0,
        "avg_verify_seconds": round(verify_total / len(done), 2) if done else 0.0,
        "avg_total_seconds": round((assess_total + verify_total) / len(done), 2) if done else 0.0,
        "est_input_tokens": est_chars // 3,
        "mock": CONFIG.llm_mock,
        "model": CONFIG.llm_model,
    }

    results_path.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = EVAL_DIR / report_name
    report_path.write_text(build_report(rows, summary), encoding="utf-8")

    print("")
    print(f"复核前：漏报率 {_fmt_pct(summary['assess']['miss_rate'])}，误报率 {_fmt_pct(summary['assess']['false_alarm_rate'])}，"
          f"F1 {_fmt_f1(summary['assess']['f1'])}")
    print(f"复核后：漏报率 {_fmt_pct(summary['verify']['miss_rate'])}，误报率 {_fmt_pct(summary['verify']['false_alarm_rate'])}，"
          f"F1 {_fmt_f1(summary['verify']['f1'])}")
    print(f"结果：{results_path}")
    print(f"报告：{report_path}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
