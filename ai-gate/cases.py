"""测试用例加载：CSV 格式（用例ID,用例名称,功能模块,验收标准,启用）。"""
import csv
from pathlib import Path

from config import CONFIG

DISABLED_VALUES = {"否", "0", "false", "False"}


def load_cases(cases_dir=None):
    cases_path = Path(cases_dir or CONFIG.cases_dir)
    if not cases_path.exists():
        return []

    cases = []
    for path in sorted(cases_path.glob("*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if (row.get("启用") or "是").strip() in DISABLED_VALUES:
                    continue
                case_id = (row.get("用例ID") or "").strip()
                if not case_id:
                    continue
                cases.append(
                    {
                        "id": case_id,
                        "title": (row.get("用例名称") or "").strip(),
                        "module": (row.get("功能模块") or "").strip(),
                        "expect": (row.get("验收标准") or "").strip(),
                        "source": "csv",
                    }
                )
    return cases
