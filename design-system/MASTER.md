# 设计系统主文件 · 护理不良事件模式分析系统

> **真源**：`design-system/tokens.json`（v1.0.0）。本文件解释**为什么**这样定，
> 详细规范（色彩 / 字体 / 间距 / 控件七态 / 图标清单）见 `docs/DESIGN.md`。

---

## 一、目录结构

| 路径 | 角色 |
|---|---|
| `design-system/tokens.json` | **唯一真源**：色值、字号、间距、圆角、动效时长、深浅两套配色、图标清单 |
| `design-system/MASTER.md` | 本文件：决策与变更流程 |
| `design-system/draft-from-generator/` | `cf_ui_ref.py --design-system` 的**原始草稿**，未按基线改写，**不得引用**（色值与真源不同，只作留痕） |
| `src/nursing_incident_pattern/ui/theme.py` | 令牌 → QSS 的生成器与体检器 |
| `src/nursing_incident_pattern/ui/theme.template.qss` | QSS 模板（`$name` 占位符注入，不用 f-string：QSS 本身含大量花括号） |
| `theme.qss` | **生成结果**（浅色），随包分发；深色在运行期按系统设置由同一个函数生成 |
| `docs/DESIGN.md` | 详细规范与验收清单 |

---

## 二、四条不可谈判（`uis/UI_BASELINE.md` 第一节）

1. **令牌先行**：色值、字号、间距只出现在 `tokens.json`。产品代码里的裸色值由
   `python -m nursing_incident_pattern theme --check` 盯着（当前 0 处）。
2. **一屏一个主角**：主屏只有「模式族列表」一个主角，右侧详情区是它的从属，
   不与主屏争视觉权重。
3. **七态齐备**：默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错。
   加载态与空错态用动态属性（`state="loading"`、`state="empty"`、`state="error"`）
   切换 QSS 规则，实现见界面任务。
4. **深浅两套独立令牌**：深色不是浅色反相，另有一套色值。

---

## 三、关键决策与理由

| 决策 | 结论 | 理由 |
|---|---|---|
| 主色 | 唯一主色 `#175CD3`（深蓝，机构识别色系） | 基线第四节：主色只用于主按钮、选中态、关键数据，不做大面积背景 |
| 中性色 | 页面 `#F7F8F8` / 卡片 `#FFFFFF` / 分隔线 `#E3E7EA` | 基线第四节的医院系中性色，替掉生成器草稿的 `#F8FAFC` / `#E2E8F0` |
| 语义四色 | danger `#B42318` / warning `#B54708` / success `#067647` / info `#175CD3` | 医疗告警语境下红色一律表示危险；状态**必须同时有图标或文字**，不靠颜色单独承载含义 |
| 字号阶梯 | 11 / 12 / 13 / 14 / 16 / 20 / 26 / 32（基数 14） | 基线第二节：界面密度高于内容站；正文不小于 12px |
| 字号单位 | 令牌存 px，QSS 输出 pt（1px = 0.75pt @96dpi） | Qt 的字号单位本就是 pt；两套换算在 `theme.py` 里做，14px ≡ 10.5pt |
| 间距 | 4 基数、8 主格（4/8/12/16/20/24/32/40） | 基线第三节 |
| 圆角 | 4 / 6 / 8 / 12 / pill | 基线第五节：按钮圆角 6px |
| 焦点环 | 2px 主色描边 + 2px 偏移 | 基线第五节：焦点态必须可见，不准 `outline: none` 了事（QSS 无 `outline`，用描边实现） |
| 阴影 | `card` / `popover` 两级 | **QSS 不支持 `box-shadow`**：这两级由 `QGraphicsDropShadowEffect` 在代码里按令牌施加；界面分层主要靠 1px hairline 与轻微底色差 |
| 动效 | 四档 120 / 180 / 240 / 320ms | 基线第六节；只用在按钮按下位移、抽屉进出、托盘角标三处 |
| 减少动效 | 系统级 `QStyleHints.animationDuration()` + 应用级 `QSettings` 开关，任一命中即四档归零 | Web 的 `@media (prefers-reduced-motion: reduce)` 在 Qt 侧无对应媒体查询，等价实现在 `ui/motion.py` |
| 图标 | Lucide（MIT）SVG，`QSvgRenderer` 渲染 | 基线第五、八节：禁 emoji 当图标、禁 PNG 缩放、禁 Qt 内置方块图标 |
| 表格 | `QTableView` + `QAbstractTableModel`，粘性表头、行悬停、数值右对齐 + 等宽数字、超 200 行虚拟滚动 | 基线第五、八节 |

---

## 四、变更流程

1. 改 `design-system/tokens.json`（不要改 `theme.qss`、不要改 `theme.template.qss` 里的占位符写法）；
2. `python -m nursing_incident_pattern theme --write` 重新生成 `theme.qss`；
3. `python -m nursing_incident_pattern theme --check` 体检，须「通过」；
4. `python3 ../cf_ui_ref.py --audit .` 机检，须 0 error；
5. `pytest tests/test_theme.py` 须全绿。

令牌版本号随 `tokens.json` 的 `meta.version` 递增；改动记在 `progress.txt`。

---

## 五、已知偏离项（相对 `uis/UI_BASELINE.md`）

| 偏离 | 原因 | 落地方式 |
|---|---|---|
| `prefers-reduced-motion` 媒体查询 | Qt 无媒体查询 | `ui/motion.py` 等价实现（系统 + 应用双开关），主题文件保留该名称便于跨端核对 |
| Web 四视口（1440/1024/768/390） | 桌面端无浏览器视口 | 改写为三档窗口尺寸（1440×900 / 1200×800 / 1024×768） |
| `box-shadow` 令牌 | QSS 不支持 | 两级阴影令牌由 `QGraphicsDropShadowEffect` 施加 |
| `rem` 字号 | QSS 无 rem | 字号走 pt 换算，换算表在 `theme.py` |
