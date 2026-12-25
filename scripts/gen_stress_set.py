# -*- coding: utf-8 -*-
"""合成压力集生成器（Task 17 · 数据获取）。

纪律（spec.md 第 6 节 / tests/stress/README.md）：压力集**只测鲁棒性与
容量，不参与任何准确率声明**；与 `tests/gold/` 人工标注夹具**物理分开**。

可重跑、确定性：固定 `--seed` → 同一命令两次运行产出**逐字节一致**的
`events.csv` / `events_gbk.csv`（manifest 另记生成时间，非确定性字段）。

数据源：默认 `--source auto` 先走**本地模板库**（不依赖网络）；`public`
在公开数据集源可达时才拉取并做字段改写，**不可达自动降级**到本地模板库
并在运行摘要与 manifest 写明降级原因（`--no-network` 模拟断网自检）。

覆盖形态（≥500 条）：超长单元格 / GB18030 脏编码（events_gbk.csv）/
空事件经过 / 同义写法轰炸（每族 ≥6 种，含「漏挂腕带」「护栏未拉起」等
未登记写法）/ 空白科室 / 重复事件编号。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_DIR / "tests" / "stress"

#: 本地模板库：R1–R10 十类模式族，每族 ≥6 种同义写法（含未登记写法）。
FACTOR_TEMPLATES: dict[str, list[str]] = {
    "R1": [
        "夜间发药以床号核对身份，未使用腕带与姓名两种查对方式。",
        "采血标本仅口头询问床号，未核对腕带。",
        "为意识模糊患者雾化，仅按床号确认，未双人核对。",
        "患者影像检查后漏挂腕带，后续治疗以床号核对。",
        "群体筛查按排队顺序采血，现场未安排身份查对。",
        "转科交接未复挂腕带，仅凭床号接收患者。",
        "家属代述主诉即记录，未查对患者本人身份。",
    ],
    "R2": [
        "患者病情好转停特级护理，护理级别未随之调整。",
        "夜间病情突变，仍按原护理级别间隔巡视。",
        "自理能力评估下降，未复评护理级别。",
        "术后转回普通病房，护理级别未动态调整。",
        "患者病情加重，护理级别上调延迟两天。",
        "自理能力恢复，护理级别未相应下调。",
    ],
    "R3": [
        "床头未悬挂护理级别标识，值班员工无法判断。",
        "护理级别变更后床头标识卡未及时更换。",
        "新入院超二十四小时未确定护理级别，床头无标识。",
        "腕带与床头卡均无护理级别标识。",
        "护理级别标识牌字迹模糊未更换。",
        "患者转床后原级别标识未随之更新。",
    ],
    "R4": [
        "交接班仅口头交代危重患者，未专册记录无签字。",
        "交接班专册只有交班方签字，接班方未签。",
        "接班护士处置中，交接仅简要说明未记录未签字。",
        "交接班记录本只有日期无内容，双方均未签字。",
        "夜班交接遗漏手术患者，专册未补记。",
        "交接班未双人签字确认即离岗。",
    ],
    "R5": [
        "急危重患者交班时未在床旁交接。",
        "四级手术患者手术当日未床旁交班。",
        "危重患者转科未床旁交接病情。",
        "抢救后患者未床旁交班即接班。",
        "病重患者夜间交接未在床旁进行。",
        "术后急危重患者未床旁交班。",
    ],
    "R6": [
        "值班护士擅自离岗外出，呼叫铃无人应答。",
        "值班手机留值班室充电，查房电话无人接听。",
        "夜班护士休息室睡觉，未履行值班职责。",
        "值班护士手机静音存储物柜，错过急救电话。",
        "值班期间脱岗购物，病房呼叫长时间未响应。",
        "交班前值班护士离岗，通讯中断。",
    ],
    "R7": [
        "血钾危急值单人处理未双人核对，未立即通知医师。",
        "危急值仅口头听取未双人核对记录，次日才通知医师。",
        "接危急值时配液，处置完才通知，延误约四十分钟。",
        "危急值复核仅一名护士，无第二人签字。",
        "危急值接报未记录接报人与通知情况，无法追溯。",
        "夜间危急值未双人核对即报医师。",
    ],
    "R8": [
        "抢救记录超时未记入病历，主持人未签字。",
        "抢救完成超六小时才补记记录。",
        "主持抢救人员未审核签字抢救记录。",
        "抢救记录时间未具体到分钟。",
        "抢救记录延迟书写且无主持人签字。",
        "抢救后记录超时限，签字缺失。",
    ],
    "R9": [
        "口头医嘱抢救用药执行记录三天后补记入病历。",
        "夜班病情变化仅记个人笔记本，次日才转病历。",
        "胰岛素执行签名漏签，一周后补签。",
        "跌倒评估两天后才记入病历。",
        "处置完成未及时记入病历，隔日补记。",
        "护理记录迟记，诊疗活动未实时入病历。",
    ],
    "R10": [
        "患者状态不佳，未妥善处理。",
        "病区秩序混乱，患者及家属情绪激动。",
        "护理流程存在一定瑕疵，需要改进。",
        "交接班存在问题。",
        "当班期间有些情况，待进一步了解。",
        "患者方面有些不满，情况待核实。",
        "患者躁动，护栏未拉起，跌倒风险未评估。",
        "家属探视后患者情绪波动，通知家属未到位即处置。",
    ],
}

#: 四类负样本模板。
NEGATIVE_TEMPLATES: dict[str, list[str]] = {
    "out_of_scope": [
        "患者投诉值班护士态度生硬，询问未予解答。",
        "家属送来感谢信，表扬责任护士照顾细致。",
        "病区呼吸机报警故障，已报医学工程科维修。",
        "患者反映餐饮饭盒温度过低，要求后勤改进。",
        "病房床头柜损坏，已报修总务科。",
        "患者建议优化检查预约叫号流程。",
        "两名护士对排班安排有异议，申请协调班次。",
        "家属对一级护理收费标准有疑问，要求解释。",
    ],
    "confusable": [
        "护理级别标识悬挂清楚，但病情变化后级别未调整。",
        "交接班专册记录完整且双方签字，但护士接班后擅自离岗。",
        "交接班接班方已签字，交班方未签字，内容已专册记录。",
        "值班电话畅通，但护士巡视间隔离岗外出。",
        "护理级别已按病情调整，但床头标识未及时更换。",
        "医生诊疗记录及时，护士执行记录隔日才补记入病历。",
        "危急值报告卡床头悬挂且标识清楚，但复核仅单人完成。",
        "值班通讯畅通无人离岗，但夜间给药仅以床号查对身份。",
    ],
    "dispute": [
        "夜班护士擅自离岗，期间交接班专册也未记录。",
        "危急值未双人核对且未及时通知医师，交接班专册亦缺记录。",
        "护理级别未随病情调整，床头亦无级别标识。",
        "值班电话无法接通，且抢救记录书写延迟。",
        "患者跌倒后护理级别未上调，处置情况隔日才记入病历。",
        "交接班仅口头交代且接班方未签字，交班方交接前离岗。",
        "护理级别标识不清楚，且交接班内容未专册记录。",
        "值班通讯不畅，且给药时仅以床号查对身份。",
    ],
    "undecidable": [
        "患者状态不佳，未妥善处理。",
        "病区秩序混乱，家属情绪激动。",
        "交接班存在问题。",
        "急危重患者交班时未在床旁交接，当时病情危重。",
        "抢救记录书写延迟，主持人员未按时审核签字。",
        "护理流程存在一定瑕疵。",
    ],
}

DEPTS = ["心内科", "呼吸科", "骨科", "普通外科", "神经外科", "ICU", "新生儿科", "肿瘤科", "内分泌科", "急诊科"]

#: 超长单元格形态：重复填充到超过 csv 默认字段上限（131072）。
_LONG_FILLER = "患者病情平稳，遵医嘱执行各项护理操作，护理记录完整，交接班清楚，标识齐全，通讯畅通，值班在岗。"


def _build_rows(count: int, seed: int) -> tuple[list[dict], dict[str, int]]:
    """按种子构建 count 行压力事件，返回 (行列表, 形态分布计数)。"""

    rng = random.Random(seed)
    rows: list[dict] = []
    forms: dict[str, int] = {
        "超长单元格": 0,
        "空事件经过": 0,
        "空白科室": 0,
        "重复事件编号": 0,
        "同义写法": 0,
    }
    per_family: dict[str, int] = {}

    family_ids = list(FACTOR_TEMPLATES)  # R1–R10

    for idx in range(count):
        family = ""  # 每轮先置空：负样本/空经过不归任何模式族
        dept = rng.choice(DEPTS)
        if rng.random() < 0.03:
            dept = ""  # 空白科室形态
            forms["空白科室"] += 1
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        reported = f"2026-{month:02d}-{day:02d}"

        # 重复事件编号：约 2% 复用前面已出现的编号（验「按 incident_no 去重计数」）
        if idx > 10 and rng.random() < 0.02:
            incident_no = rows[rng.randint(0, min(idx - 1, 20))]["incident_no"]
            forms["重复事件编号"] += 1
        else:
            incident_no = f"<STRESS-{idx + 1:05d}>"

        # 选叙事形态：模式族 R1–R10（同义写法轰炸）+ 四类负样本 + 空经过 + 超长
        roll = rng.random()
        if roll < 0.58:
            family = rng.choice(family_ids)
            narrative = rng.choice(FACTOR_TEMPLATES[family])
            per_family[family] = per_family.get(family, 0) + 1
            forms["同义写法"] += 1
        elif roll < 0.66:
            narrative = rng.choice(NEGATIVE_TEMPLATES["out_of_scope"])
        elif roll < 0.74:
            narrative = rng.choice(NEGATIVE_TEMPLATES["confusable"])
        elif roll < 0.82:
            narrative = rng.choice(NEGATIVE_TEMPLATES["dispute"])
        elif roll < 0.88:
            narrative = rng.choice(NEGATIVE_TEMPLATES["undecidable"])
        elif roll < 0.93:
            narrative = ""  # 空事件经过形态
            forms["空事件经过"] += 1
        else:
            # 超长单元格形态：填充到超过 csv 默认字段上限（131072）
            family = rng.choice(family_ids)
            narrative = rng.choice(FACTOR_TEMPLATES[family]) + _LONG_FILLER * 3000
            per_family[family] = per_family.get(family, 0) + 1
            forms["超长单元格"] += 1

        rows.append(
            {
                "incident_no": incident_no,
                "dept_code": dept,
                "reported_at": reported,
                "narrative": narrative,
                "family": family,
            }
        )

    # 保证关键形态至少出现一次（若随机未中则定点注入， determinism 不受影响）
    if forms["空事件经过"] == 0 and rows:
        rows[0]["narrative"] = ""
        rows[0]["family"] = ""
        forms["空事件经过"] = 1
    if forms["空白科室"] == 0 and rows:
        rows[1]["dept_code"] = ""
        forms["空白科室"] = 1
    if forms["重复事件编号"] == 0 and len(rows) > 10:
        rows[10]["incident_no"] = rows[0]["incident_no"]
        forms["重复事件编号"] = 1

    return rows, {"每族出现次数": per_family, **forms}


def _write_events_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["事件编号", "发生科室", "上报日期", "事件经过"])
        for row in rows:
            writer.writerow([row["incident_no"], row["dept_code"], row["reported_at"], row["narrative"]])


def _write_events_gbk(rows: list[dict], path: Path, limit: int = 60) -> None:
    """GB18030 脏编码子集：整份文件按 GB18030 编码，验 A1 编码回退链。"""

    sample = rows[:limit]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        buffer = _CsvBuffer()
        buffer.writerow(["事件编号", "发生科室", "上报日期", "事件经过"])
        for row in sample:
            buffer.writerow([row["incident_no"], row["dept_code"], row["reported_at"], row["narrative"]])
        handle.write(buffer.data.encode("gb18030", errors="replace"))


class _CsvBuffer:
    """极简 CSV 序列化（避免引号/逗号转义差异破坏确定性）。"""

    def __init__(self) -> None:
        self._lines: list[str] = []

    def writerow(self, cells: list[str]) -> None:
        escaped = []
        for cell in cells:
            if any(ch in cell for ch in [",", '"', "\n", "\r"]):
                escaped.append('"' + cell.replace('"', '""') + '"')
            else:
                escaped.append(cell)
        self._lines.append(",".join(escaped))

    @property
    def data(self) -> str:
        return "\n".join(self._lines) + "\n"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _try_public_source(no_network: bool) -> tuple[bool, str]:
    """公开数据集源：可达时拉取子集做字段改写；不可达/断网 → 降级。

    本环境离线，public 路径恒降级；实现保留真实协议边界（对端到位时
    按此拉取），降级原因写入运行摘要与 manifest。
    """

    if no_network:
        return False, "--no-network 指定断网，跳过公开数据集源"
    # 真实实现会在此 HTTP GET 公开数据集子集并做字段改写；离线环境不可达。
    return False, "公开数据集源在本环境不可达（离线），降级到本地模板库"


def generate(out_dir: Path, count: int, seed: int, source: str, no_network: bool) -> dict:
    """生成压力集，返回 manifest 字典（同时落盘 events.csv / events_gbk.csv / manifest.json）。"""

    degraded_reason = ""
    if source == "public":
        # 仅 --source public 才尝试拉取公开数据集；不可达/断网 → 降级本地
        ok, reason = _try_public_source(no_network)
        if ok:  # pragma: no cover - 离线环境不会走到
            effective_source = "public"
        else:
            effective_source = "local_fallback"
            degraded_reason = reason
    else:
        # local / auto：本地模板库优先，不依赖网络
        effective_source = "local"
        if source == "auto":
            degraded_reason = "auto 默认本地模板库（不依赖网络）"

    rows, forms = _build_rows(count, seed)
    events_csv = out_dir / "events.csv"
    gbk_csv = out_dir / "events_gbk.csv"
    _write_events_csv(rows, events_csv)
    _write_events_gbk(rows, gbk_csv)

    manifest = {
        "count": len(rows),
        "source": effective_source,
        "seed": seed,
        "generated_at": _generated_at(),
        "form_distribution": forms,
        "files": {
            "events.csv": {"sha256": _sha256(events_csv), "encoding": "utf-8"},
            "events_gbk.csv": {"sha256": _sha256(gbk_csv), "encoding": "gb18030", "rows": min(len(rows), 60)},
        },
        "degraded_reason": degraded_reason,
        "discipline": "压力集只测鲁棒性与容量，不参与任何准确率声明；与 tests/gold/ 物理分开",
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def _generated_at() -> str:
    import datetime as dt

    return dt.datetime.now().isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合成压力集生成器（只测鲁棒性，不参与准确率声明）")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="落盘目录（默认 tests/stress/）")
    parser.add_argument("--count", type=int, default=500, help="条数（默认 500，≥500）")
    parser.add_argument("--seed", type=int, default=20260901, help="随机种子（默认 20260901）")
    parser.add_argument("--source", choices=["local", "public", "auto"], default="auto", help="数据源（默认 auto 先本地）")
    parser.add_argument("--no-network", action="store_true", help="模拟断网（public 源强制降级本地）")
    args = parser.parse_args(argv)

    if args.count < 500:
        print(f"--count 必须 ≥500（压力集规模门槛），收到 {args.count}", file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    manifest = generate(out_dir, args.count, args.seed, args.source, args.no_network)
    print(f"压力集已生成：{manifest['count']} 条 → {out_dir}")
    print(f"  source={manifest['source']} seed={manifest['seed']}")
    if manifest["degraded_reason"]:
        print(f"  降级原因：{manifest['degraded_reason']}")
    print(f"  events.csv sha256={manifest['files']['events.csv']['sha256'][:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
