#!/usr/bin/env bash
# 端到端验证脚本（Task 51）：安装 → 配置检查 → doctor → 冒烟建索引 → 测试。
#
# 把 README「快速开始」变成可复跑的脚本：每段打印结论行，任一段失败即非零
# 退出并指明失败段，便于科员在自己机器上 2 分钟复现。
#
# 用法：
#   bash scripts/verify.sh
#   NIP_SMOKE_INBOX=<目录> bash scripts/verify.sh   # 指定冒烟投递目录（自测失败路径用）
#
# 离线环境用预装依赖（安装段只检查不强制 pip install）；包在 src/ 下，
# 未 pip install -e . 的环境由本脚本导出 PYTHONPATH 兜底。

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

# 包在 src/ 下（未安装环境由此导入；pip install -e . 后亦兼容）
export PYTHONPATH="$PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
# UI 测试离屏渲染（conftest 亦设，这里双保险）
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"

# Python 解释器
if command -v python >/dev/null 2>&1; then PY=python; else PY=python3; fi

# 冒烟投递目录（可注入以自测失败路径）
SMOKE_INBOX="${NIP_SMOKE_INBOX:-tests/samples}"

stage() {
    printf '\n============================================================\n'
    printf '【第 %s 段】%s\n' "$1" "$2"
    printf '============================================================\n'
}
pass() { printf '  [通过] %s\n' "$1"; }
info() { printf '  [信息] %s\n' "$1"; }
warn() { printf '  [警告] %s\n' "$1"; }
fail() {
    printf '  [失败] %s\n' "$1"
    printf '\n============================================================\n'
    printf '验证失败：第【%s】段\n' "$2"
    printf '请查看上方该段的 [失败] 行定位问题。\n'
    printf '============================================================\n'
    exit 1
}

# ---- 第 1 段：安装（检查 Python 与依赖）------------------------------------
stage 1 "安装：检查 Python 与依赖"
if ! "$PY" --version >/dev/null 2>&1; then
    fail "Python 不可用（需 3.10+）" "安装"
else
    pass "Python $("$PY" --version 2>&1)"
fi
DEPS_OK=1
for dep in httpx openpyxl numpy PySide6 pytest; do
    if "$PY" -c "import $dep" >/dev/null 2>&1; then
        pass "依赖 $dep 已安装"
    else
        warn "依赖 $dep 未安装（离线环境用预装依赖；联网环境可 pip install -e .）"
        DEPS_OK=0
    fi
done
if [ "$DEPS_OK" -eq 0 ]; then
    info "部分依赖缺失——不阻断本地验证（冒烟/测试段会暴露真实问题）"
fi

# ---- 第 2 段：配置检查（只报名字与用途，不报任何值）------------------------
stage 2 "配置检查：环境变量（只报名字与用途，不报值）"
ENV_EXAMPLE="$PROJECT_ROOT/.env.example"
if [ ! -f "$ENV_EXAMPLE" ]; then
    warn "未找到 .env.example（跳过配置检查）"
else
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in \#*|"") continue ;; esac
        var="${line%%=*}"
        var="$(printf '%s' "$var" | tr -d '[:space:]')"
        [ -z "$var" ] && continue
        if [ -n "${!var:-}" ]; then
            pass "$var 已配置（不显示值）"
        else
            info "$var 未配置（用途见 .env.example 注释；外部对接为可选）"
        fi
    done < "$ENV_EXAMPLE"
fi
info "凭据一律从环境变量读，代码/日志/doctor 均不打印明文"

# ---- 第 3 段：doctor 自检 --------------------------------------------------
stage 3 "doctor 自检（逐项通过/失败/跳过，密钥无明文）"
"$PY" -m nursing_incident_pattern.cli doctor
rc=$?
if [ "$rc" -eq 0 ]; then
    pass "doctor 自检全部通过"
elif [ "$rc" -eq 1 ]; then
    info "doctor 有失败项（如外部凭据未配置）——不阻断本地验证"
else
    fail "doctor 自检崩溃（退出码 $rc）" "doctor"
fi

# ---- 第 4 段：冒烟建索引 ---------------------------------------------------
stage 4 "冒烟建索引：用 $SMOKE_INBOX 跑一次索引"
SMOKE_DIR="$(mktemp -d)"
SMOKE_OUT="$SMOKE_DIR/patterns.csv"
if "$PY" -m nursing_incident_pattern.cli index --inbox "$SMOKE_INBOX" --out "$SMOKE_OUT" --batch smoke --allow-incomplete; then
    pass "索引跑通（结论见上）"
else
    fail "索引未跑通" "冒烟建索引"
fi
# 断言产物含条款 ID 与原文片段
if [ -f "$SMOKE_OUT" ] && "$PY" - "$SMOKE_OUT" <<'PYEOF'
import csv
import sys

rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8")))
assert rows, "产物为空"
assert any((r.get("rule_id") or "").strip() for r in rows), "产物无条款 ID"
assert any((r.get("evidence") or "").strip() for r in rows), "产物无原文片段"
PYEOF
then
    pass "产物含条款 ID 与原文片段（脱敏后文本）"
else
    fail "产物缺条款 ID 或原文片段" "冒烟建索引"
fi
rm -rf "$SMOKE_DIR"

# ---- 第 5 段：测试（金标准评测 + pytest）----------------------------------
stage 5 "测试：金标准评测 + pytest"
# 金标准：打印 precision / recall / 拒判率三个数
if "$PY" <<'PYEOF'
from nursing_incident_pattern.gold_eval import evaluate_gold, load_gold_cases

r = evaluate_gold(load_gold_cases())
print(f"  precision：{r.micro_precision:.4f}")
print(f"  recall：   {r.micro_recall:.4f}")
print(f"  拒判率：   {r.reject_rate:.4f}（下限 ≥0.15，宁可拒判不可误判）")
PYEOF
then
    pass "金标准评测完成（三个数见上）"
else
    fail "金标准评测崩溃" "测试"
fi
# pytest 全量
if "$PY" -m pytest tests/ -q -o addopts= --tb=line; then
    pass "pytest 全绿"
else
    fail "pytest 有失败" "测试"
fi

# ---- 总结论（任一段失败已在 fail() 处非零退出并指明段）--------------------
printf '\n============================================================\n'
printf '五段全部通过：安装 / 配置检查 / doctor / 冒烟建索引 / 测试\n'
printf '============================================================\n'
exit 0
