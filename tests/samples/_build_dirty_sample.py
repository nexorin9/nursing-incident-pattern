"""生成 `tests/samples/` 里的真实形态样例（护理部投递目录的脏数据长什么样）。

样例里刻意埋了五件现场常见的事：

1. **合并表头**：第一行只有一个标题，真表头在第二行；
2. **GB18030 混编**：同一份文件里一部分单元格是 UTF-8、一部分是 GBK；
3. **空行**与**坏行**（字段数多于表头列数）；
4. **超长单元格**：单格 14 万字符，超过 csv 默认字段上限，验证读取时抬限；
5. **一条空事件经过**：留空交由判定层拒判，不硬凑类别。

编码混编靠「逐单元格指定编码」造出来：整份文件先按 latin-1 逐字节落地，
读的时候再逐格按回退链解回真实文本。

    python tests/samples/_build_dirty_sample.py
"""

from __future__ import annotations

import pathlib

HERE = pathlib.Path(__file__).resolve().parent

#: 超长单元格的目标长度（超过 csv 默认的 131072 字段上限）。
LONG_CELL_LENGTH = 140_000


def _filler(length: int) -> str:
    """不含任何触发词的长文本（避免长句本身被误判成判定依据）。

    截断到句末标点处收尾，保证后面接的触发句仍是一句独立的话——证据句要
    是原文里一段连续、可读的片段。
    """

    unit = "护理部当班巡视记录：病房秩序良好，物品摆放整齐，消毒液效期内，垃圾清运及时。"
    reps = length // len(unit) + 1
    text = (unit * reps)[:length]
    cut = text.rfind("。")
    return text[: cut + 1] if cut > 0 else text


def _write_mixed(path: pathlib.Path, rows: list[list[tuple[str, str]]]) -> None:
    """按「每格指定编码」写出 CSV；单元格内含逗号时加引号。"""

    chunks: list[str] = []
    for row in rows:
        parts: list[str] = []
        for text, codec in row:
            cell = text.replace('"', '""')
            if "," in cell or "\n" in cell:
                cell = f'"{cell}"'
            parts.append(cell.encode(codec).decode("latin-1"))
        chunks.append(",".join(parts))
    path.write_bytes("\r\n".join(chunks).encode("latin-1"))


def build_events_dirty() -> None:
    """主样例：合并表头 + 混编编码 + 空行 + 坏行 + 超长单元格 + 空事件经过。"""

    rows: list[list[tuple[str, str]]] = [
        # 合并表头：只有标题，后四格为空
        [("护理不良事件报告表", "utf-8"), ("", "utf-8"), ("", "utf-8"), ("", "utf-8"), ("", "utf-8")],
        # 真正的表头行
        [
            ("事件编号", "utf-8"),
            ("发生科室", "utf-8"),
            ("上报日期", "utf-8"),
            ("事件经过", "utf-8"),
        ],
        # R1：以床号代替身份标识
        [
            ("<EX-001>", "utf-8"),
            ("内科", "utf-8"),
            ("2026-03-04", "utf-8"),
            ("转运交接时仅以床号核对患者身份，未使用姓名或腕带双重核对。", "utf-8"),
        ],
        # R3：护理级别未明确标识
        [
            ("<EX-002>", "utf-8"),
            ("外科", "utf-8"),
            ("2026-03-05", "utf-8"),
            ("患者护理级别由三级调整为一级，当班未作任何标识。", "utf-8"),
        ],
        # R4：交接班未专册记录且未双人签字
        [
            ("<EX-003>", "utf-8"),
            ("骨科", "utf-8"),
            ("2026-03-05", "utf-8"),
            ("夜班交班采用口头方式，未专册记录也未双人签字。", "utf-8"),
        ],
        # R6：擅自离岗 + 通讯不畅（命中两个因素）
        [
            ("<EX-004>", "utf-8"),
            ("ICU", "utf-8"),
            ("2026-03-06", "utf-8"),
            ("值班护士私自离岗外出，未在指定地点休息，期间电话联系不上。", "utf-8"),
        ],
        # R7：危急值单人核对 + 未通知医师（命中两个因素）
        [
            ("<EX-005>", "utf-8"),
            ("急诊科", "utf-8"),
            ("2026-03-06", "utf-8"),
            ("危急值报告由一人核对后直接处理，未通知医师。", "utf-8"),
        ],
        # GBK 单元格：护理级别未标明
        [
            ("<EX-006>", "utf-8"),
            ("产科", "utf-8"),
            ("2026-03-07", "utf-8"),
            ("护理级别调整后未在床头卡标明患者护理级别。", "gb18030"),
        ],
        # 空事件经过：交给判定层拒判
        [
            ("<EX-007>", "utf-8"),
            ("儿科", "utf-8"),
            ("2026-03-07", "utf-8"),
            ("", "utf-8"),
        ],
        # 超长单元格（超过 csv 默认字段上限）
        [
            ("<EX-008>", "utf-8"),
            ("肿瘤科", "utf-8"),
            ("2026-03-08", "utf-8"),
            (
                _filler(LONG_CELL_LENGTH)
                + "转运交接时仅以床号核对患者身份，未使用姓名或腕带双重核对。",
                "utf-8",
            ),
        ],
        # 空行
        [("", "utf-8"), ("", "utf-8"), ("", "utf-8"), ("", "utf-8"), ("", "utf-8")],
        # 坏行：字段数多于表头列数
        [
            ("<EX-009>", "utf-8"),
            ("呼吸内科", "utf-8"),
            ("2026-03-09", "utf-8"),
            ("呼吸机管路脱落已重新连接", "utf-8"),
            ("待补", "utf-8"),
        ],
        # 非不良事件：无条款支撑，标待确认
        [
            ("<EX-010>", "utf-8"),
            ("普外科", "utf-8"),
            ("2026-03-09", "utf-8"),
            ("患者及家属对护理服务表示满意，主管护士耐心解释并当面致歉。", "utf-8"),
        ],
        # GBK 单元格：设备报修，非护理不良事件
        [
            ("<EX-011>", "utf-8"),
            ("设备科", "utf-8"),
            ("2026-03-09", "utf-8"),
            ("监护仪报警未处理，已报修等待厂家更换电源模块。", "gb18030"),
        ],
    ]
    _write_mixed(HERE / "events_dirty.csv", rows)


def build_events_alias() -> None:
    """第二份样例：换一套列名（各科室模板不一致），日期用 `2026/03/10` 写法。"""

    rows: list[list[tuple[str, str]]] = [
        [("不良事件上报表", "utf-8"), ("", "utf-8"), ("", "utf-8"), ("", "utf-8")],
        [
            ("事件号", "utf-8"),
            ("科室", "utf-8"),
            ("报告日期", "utf-8"),
            ("经过", "utf-8"),
        ],
        [
            ("<EX-012>", "utf-8"),
            ("血液科", "utf-8"),
            ("2026/03/10", "utf-8"),
            ("交接班内容未专册记录，仅由接班护士单方签字确认。", "utf-8"),
        ],
    ]
    _write_mixed(HERE / "events_alias.csv", rows)


def build_missing_columns() -> None:
    """第三份样例：表头缺「事件经过」列，整批拒收并报出缺哪列。"""

    rows: list[list[tuple[str, str]]] = [
        [
            ("事件编号", "utf-8"),
            ("发生科室", "utf-8"),
            ("上报日期", "utf-8"),
            ("整改要求", "utf-8"),
        ],
        [
            ("<EX-013>", "utf-8"),
            ("肿瘤科", "utf-8"),
            ("2026-03-11", "utf-8"),
            ("送检标本标签脱落，已重新打印并核对。", "utf-8"),
        ],
    ]
    _write_mixed(HERE / "events_missing_column.csv", rows)


if __name__ == "__main__":
    build_events_dirty()
    build_events_alias()
    build_missing_columns()
    for name in sorted(p.name for p in HERE.glob("*.csv")):
        size = (HERE / name).stat().st_size
        print(f"{name}: {size} bytes")
