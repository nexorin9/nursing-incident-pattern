"""统一严格模板 + 提示词资产验收（Task 43 · 核心差异化 M8）。

覆盖：**缺键即报错**（StrictUndefined 等价，抛错带缺失键名，不产出半截
提示词、不把缺键当空串）、**模板引用条款存在性校验**（引用 R1–R10 之外
的条款 ID 启动即报）、**渲染快照**、四类提示词资产带版本号落盘、注释剥离
（注释里 `$key` 示例不算占位符）、渲染后残留占位符报错、资产缺失/无版本号
报错、validate_assets 启动校验四类。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.gateway.templates import (
    PROMPT_ASSETS,
    PROMPTS_DIR,
    PromptAsset,
    TemplateError,
    load_asset,
    render,
    validate_assets,
)
from nursing_incident_pattern.rules import RULES


# -- 四类资产带版本号落盘 + 启动校验 ----------------------------------------


def test_all_four_assets_exist_with_version():
    """四类提示词资产（因素抽取/模式说明/整改建议/map-reduce 中间点评分）
    各一份带版本号的模板文件。"""

    assert set(PROMPT_ASSETS) == {
        "factor_extraction", "pattern_description", "remediation", "map_reduce_scoring"
    }
    for name in PROMPT_ASSETS:
        asset = load_asset(name)
        assert asset.version, f"{name} 缺版本号"
        assert asset.version == "1.0.0"
        assert asset.path.is_file()


def test_validate_assets_startup():
    """启动校验四类资产：文件存在 + 版本号 + 条款引用存在。"""

    assets = validate_assets()
    assert set(assets) == set(PROMPT_ASSETS)
    for name, asset in assets.items():
        assert isinstance(asset, PromptAsset)
        # 条款引用都在条款表里
        for ref in asset.clause_refs:
            assert ref in RULES, f"{name} 引用了不存在的条款 {ref}"


def test_factor_extraction_references_valid_clauses():
    """因素抽取模板引用 R1–R9 因素域，全部存在于条款表。"""

    asset = load_asset("factor_extraction")
    assert "R1" in asset.clause_refs
    assert "R9" in asset.clause_refs
    for ref in asset.clause_refs:
        assert ref in RULES


# -- 缺键即报错（StrictUndefined 等价）--------------------------------------


def test_missing_key_raises_with_key_name():
    """缺上下文键 → 抛错带缺失键名，不产出半截提示词。"""

    asset = load_asset("factor_extraction")  # 占位符 $narrative
    with pytest.raises(TemplateError) as exc_info:
        render(asset, {})  # 缺 narrative
    assert "narrative" in str(exc_info.value), "报错须带缺失键名"
    assert "缺上下文键" in str(exc_info.value)


def test_missing_key_does_not_treat_as_empty():
    """缺键不当空串：渲染终止抛错，不返回半截提示词。"""

    asset = load_asset("map_reduce_scoring")  # 占位符 question/rule_id/...
    # 只给部分键 → 缺键抛错（不把缺键当空串继续渲染）
    with pytest.raises(TemplateError):
        render(asset, {"question": "本季度问题？"})  # 缺 rule_id/pattern_name/...
    # 给全键 → 正常渲染
    full = {
        "question": "本季度问题？", "rule_id": "R1", "pattern_name": "身份查对缺失族",
        "event_count": 10, "dept_count": 3,
    }
    rendered = render(asset, full)
    assert "本季度问题？" in rendered
    assert "$" not in rendered.replace("$key", "")  # 无残留占位符（除注释剥离后）


def test_unknown_placeholder_in_text_raises():
    """模板文本里有占位符但上下文没给 → 抛错带键名。"""

    with pytest.raises(TemplateError) as exc_info:
        render("因素：$factor，科室：$dept", {"factor": "查对"})  # 缺 dept
    assert "dept" in str(exc_info.value)


# -- 模板引用条款存在性校验 --------------------------------------------------


def test_clause_ref_not_in_rule_table_raises(tmp_path):
    """模板引用 R1–R10 之外的条款 ID → 加载即报（启动校验）。"""

    bad = tmp_path / "bad_asset.txt"
    bad.write_text("# 坏资产 · 版本 1.0.0\n请按 R99 条款核对。\n", encoding="utf-8")
    with pytest.raises(TemplateError) as exc_info:
        load_asset("bad_asset", prompts_dir=tmp_path)
    assert "R99" in str(exc_info.value)
    assert "不存在" in str(exc_info.value)


def test_clause_ref_valid_loads(tmp_path):
    """模板引用存在的条款 ID（R1/R5）→ 加载通过，clause_refs 提取正确。"""

    good = tmp_path / "good_asset.txt"
    good.write_text("# 好资产 · 版本 2.1.0\n对照 R1 查对与 R5 床旁交班。\n", encoding="utf-8")
    asset = load_asset("good_asset", prompts_dir=tmp_path)
    assert asset.version == "2.1.0"
    assert set(asset.clause_refs) == {"R1", "R5"}


# -- 渲染快照 ----------------------------------------------------------------


def test_render_snapshot_factor_extraction():
    """渲染快照：因素抽取模板 + 有效上下文 → 经过填入、无残留占位符。"""

    asset = load_asset("factor_extraction")
    rendered = render(asset, {"narrative": "患者腕带未佩戴，呼叫床号给药"})
    assert "患者腕带未佩戴，呼叫床号给药" in rendered
    assert "$narrative" not in rendered
    # 模板正文的条款引用保留（R1–R9 抽取口径）
    assert "R1 身份查对方式" in rendered
    # 边界保留
    assert "不输出诊断或治疗建议" in rendered


def test_render_snapshot_remediation():
    """渲染快照：整改建议模板 + 有效上下文。"""

    asset = load_asset("remediation")
    rendered = render(
        asset,
        {
            "pattern_id": "PAT-R1-001",
            "pattern_name": "身份查对缺失族",
            "event_count": 12,
            "rule_excerpts": "- R1（国卫医发〔2018〕8 号 十、查对制度）：执行身份查对",
        },
    )
    assert "PAT-R1-001" in rendered
    assert "身份查对缺失族" in rendered
    assert "$pattern_id" not in rendered
    assert "照制度应做到什么" in rendered


def test_render_snapshot_pattern_description():
    """渲染快照：模式说明模板（naming.py 同源资产）+ 有效上下文。"""

    asset = load_asset("pattern_description")
    rendered = render(
        asset,
        {
            "pattern_id": "PAT-R4-002", "batch_ref": "2026Q1", "quarter": "2026Q1",
            "event_count": 8, "factors": "R4 交接班记录与签字", "departments": "心内科、神经外科",
            "rule_excerpts": "- R4（国卫医发〔2018〕8 号 五、值班和交接班制度）：交接班记录",
        },
    )
    assert "PAT-R4-002" in rendered
    assert "2026Q1" in rendered
    assert "$pattern_id" not in rendered
    assert "协办起草助手" in rendered


def test_render_leftover_placeholder_raises():
    """渲染后值里仍含 $key → 残留占位符报错。"""

    with pytest.raises(TemplateError) as exc_info:
        render("A=$x", {"x": "$y"})  # 值 "$y" 渲染后残留
    assert "残留" in str(exc_info.value) or "$" in str(exc_info.value)


# -- 注释剥离 ----------------------------------------------------------------


def test_comments_stripped_placeholder_not_counted():
    """整行注释剥离：注释里的 `$key` 示例不参与占位符检测。"""

    asset = load_asset("factor_extraction")
    # 头部注释含「占位符用 $key」，但 body 占位符只有 narrative（注释剥离）
    assert "key" not in asset.placeholders, "注释里的 $key 示例不算占位符"
    assert "narrative" in asset.placeholders
    # 渲染只需 narrative（注释里的 $key 不要求上下文键）
    rendered = render(asset, {"narrative": "测试经过"})
    assert "测试经过" in rendered


# -- 资产缺失 / 无版本号 -----------------------------------------------------


def test_missing_asset_raises(tmp_path):
    with pytest.raises(TemplateError):
        load_asset("nonexistent_asset", prompts_dir=tmp_path)


def test_asset_without_version_raises(tmp_path):
    nover = tmp_path / "nover.txt"
    nover.write_text("# 没有版本号的资产\n对照 R1 核对。\n", encoding="utf-8")
    with pytest.raises(TemplateError) as exc_info:
        load_asset("nover", prompts_dir=tmp_path)
    assert "版本号" in str(exc_info.value)


def test_prompts_dir_contains_four_assets():
    """prompts/ 目录四类资产文件齐备。"""

    for name in PROMPT_ASSETS:
        assert (PROMPTS_DIR / f"{name}.txt").is_file(), f"缺资产文件 {name}.txt"
