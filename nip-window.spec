# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 目录包 spec（Task 51 · 护理不良事件模式分析 桌面窗口）。

**窗口模式、无控制台**（console=False）；含 Qt 插件（PySide6 hooks 自动收集）
与 Lucide 图标资源（ui/assets）+ 提示词资产（prompts）；**不用单文件模式**
（exclude_binaries=True + COLLECT 输出目录包，启动快、便于院内分发与杀软白名单）。

构建（环境具备 PyInstaller 时）：

    pyinstaller --clean nip-window.spec

产物在 `dist/护理不良事件模式分析/`，双击其中可执行文件起主窗口。
入口脚本 `scripts/run_window.py`（起窗口 + 进入事件循环）；CLI 运维通道
（`nursing-incident-pattern` 控制台命令）另行打包或源码启动，见 docs/install.md。
"""

from PyInstaller.utils.hooks import collect_submodules

#: 随包资源：Lucide 图标 + 提示词资产 + 主题模板 + 设计令牌。
#: tokens.json 额外落到 ui/assets/（theme.find_tokens_path 的包内资源回退位），
#: theme.template.qss 落到 theme.py 同目录（find_template_path 按 __file__.parent 找）。
datas = [
    ("src/nursing_incident_pattern/ui/assets", "nursing_incident_pattern/ui/assets"),
    ("src/nursing_incident_pattern/prompts", "nursing_incident_pattern/prompts"),
    ("src/nursing_incident_pattern/ui/theme.template.qss", "nursing_incident_pattern/ui/theme.template.qss"),
    ("design-system/tokens.json", "nursing_incident_pattern/ui/assets/tokens.json"),
]

#: 业务子模块全收（gateway/storage/ui/ingest 等动态导入）。
hiddenimports = collect_submodules("nursing_incident_pattern")

a = Analysis(
    ["scripts/run_window.py"],
    pathex=["src"],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy"],  # 桌面窗口不需要
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # 目录模式（非单文件）
    name="护理不良事件模式分析",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # 窗口模式，无控制台
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="护理不良事件模式分析",
)
