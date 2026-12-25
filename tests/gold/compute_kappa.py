# -*- coding: utf-8 -*-
"""计算金标准夹具双人标注（仲裁前）的 Cohen's κ。

口径（docs/annotation-guide.md v1.0.0 第 5 节）：
  · 比较 annotator_a.label 与 annotator_b.label 在全部 60 例上的一致性；
  · κ = (p_o − p_e) / (1 − p_e)：p_o 为观察一致率，p_e 为按两人边际分布
    计算的期望一致率；
  · 标签空间取两人标签的并集（R1–R9 与 reject 中实际出现者）；
  · 门槛 κ ≥ 0.7；低于门槛须先修订标注指南再重标。

用法：python tests/gold/compute_kappa.py [--json]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

CASES_PATH = Path(__file__).resolve().parent / "cases.jsonl"
KAPPA_THRESHOLD = 0.7


def load_labels(path: Path = CASES_PATH) -> tuple[list[str], list[str], list[str]]:
    """返回 (case_id 列表, A 标签列表, B 标签列表)。"""

    case_ids: list[str] = []
    labels_a: list[str] = []
    labels_b: list[str] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            case_ids.append(row["case_id"])
            labels_a.append(row["annotator_a"]["label"])
            labels_b.append(row["annotator_b"]["label"])
    return case_ids, labels_a, labels_b


def cohens_kappa(labels_a: list[str], labels_b: list[str]) -> dict:
    """Cohen's κ 与配套统计。"""

    assert len(labels_a) == len(labels_b), "两份标注长度不一致"
    n = len(labels_a)
    observed_agreement = sum(1 for a, b in zip(labels_a, labels_b) if a == b)
    p_observed = observed_agreement / n

    labels = sorted(set(labels_a) | set(labels_b))
    count_a = Counter(labels_a)
    count_b = Counter(labels_b)
    p_expected = sum((count_a[label] / n) * (count_b[label] / n) for label in labels)

    if p_expected == 1.0:
        kappa = 1.0  # 两人标注完全同分布且全一致
    else:
        kappa = (p_observed - p_expected) / (1.0 - p_expected)

    disagreements = [
        {"index": index, "a": a, "b": b}
        for index, (a, b) in enumerate(zip(labels_a, labels_b), start=1)
        if a != b
    ]
    per_label = {
        label: {
            "a_count": count_a.get(label, 0),
            "b_count": count_b.get(label, 0),
        }
        for label in labels
    }
    return {
        "n": n,
        "observed_agreement": observed_agreement,
        "p_observed": round(p_observed, 4),
        "p_expected": round(p_expected, 4),
        "kappa": round(kappa, 4),
        "threshold": KAPPA_THRESHOLD,
        "meets_threshold": kappa >= KAPPA_THRESHOLD,
        "labels": labels,
        "per_label": per_label,
        "disagreements": disagreements,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="计算金标准双人标注 Cohen's κ")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整统计")
    args = parser.parse_args()

    case_ids, labels_a, labels_b = load_labels()
    stats = cohens_kappa(labels_a, labels_b)

    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    else:
        print(f"样本数：{stats['n']}")
        print(f"观察一致率 p_o：{stats['p_observed']}（{stats['observed_agreement']}/{stats['n']}）")
        print(f"期望一致率 p_e：{stats['p_expected']}")
        print(f"Cohen's κ：{stats['kappa']}（门槛 ≥ {stats['threshold']}）")
        print(f"是否达标：{'是' if stats['meets_threshold'] else '否——先修订标注指南再重标'}")
        print(f"分歧例数：{len(stats['disagreements'])}")
        for item in stats["disagreements"]:
            print(f"  第 {item['index']} 例：A={item['a']} B={item['b']}")
    return 0 if stats["meets_threshold"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
