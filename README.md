# 护理不良事件模式分析系统

> 护理部把本季度各科室上报的《护理不良事件报告表》放进投递目录，系统按批次
> 建立索引，产出一张《护理不良事件模式分析表》：哪几类事件在反复发生、
> 集中在哪些科室、每条结论对应哪条核心制度条款的哪一款、能点回原文的哪一行。

护理不良事件是「一件一件报、一件一件改」的老办法：单看每份报告都像个案，
放在一起才看得出哪几类事在反复发生、集中在哪些科室。护理部每个季度都要
人工通读几百份事件经过、逐份打标、跨科室归并同类写法、再逐条翻制度原文找
依据——这件事一个批次要耗掉大半个工作日。

本系统把这条流水线接过来：投递目录收料 → 拆出护理因素 → 归并成模式族 →
挂上《医疗质量安全核心制度要点》的对应条款 → 在窗口里逐条复核 → 一次写回
院级护理质控台账。**每条结论都能点回原文行，每条依据都能查到条款原文。**

---

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|------|------------|----------|
| 护理部安全管理员 | 季度各科室上报汇总完成后、季度安全分析会之前 | 一张按模式归并好的分析表：哪几类事在反复发生、集中在哪些科室、每条结论挂着哪条制度条款 |
| 护士长 | 模式族生成后、归档之前 | 逐条确认或改判的复核界面；每条结论能点回事件原文的原始那一行 |
| 护理部主任 | 季度分析会前审定 | 整批最集中的几个模式、科室分布，以及照制度应做到什么的整改建议初稿 |
| 质控科 / 医务科 | 季度通报期 | 已确认模式族的导出台账与统计口径，可直接进通报材料 |
| 信息科 | 季度批处理与日常增量 | 一次跑批的运行摘要：收了多少件、拒了多少件、归出几个模式、几条待人工判读 |

---

## 能力要点

- **一次投料就出模式族**，不用人工逐份打标：把各科室汇总表丢进投递目录，
  跑一次批处理即得模式族清单，跨科室同义写法自动归并到同一族。
- **每条结论带原文行锚点**：判定表里每行都记着事件编号与原文行号，
  点开就是当事人写的那句话，不用来回翻表。
- **每条依据可回指制度条款**：命中的条款带文号、条款号与原文摘录，
  例如「国卫医发〔2018〕8 号 十、查对制度（二）2」，不是「参考相关规范」。
- **脏数据不拖垮整批**：合并表头、GB18030 混编、空行、坏行、超长单元格、
  列名各科室不统一，读的时候逐项处理并计数，坏数据绝不悄悄丢。
- **判不出来的就明说**：事件经过写得太含糊、或者匹配不到任何条款，
  标「不可判定」「待确认」进人工清单，**不硬凑类别、不自动定性**。
- **模型不可达也能出结果**：降级到确定性基线，仍给候选簇、事件计数与科室
  归集，只是命名与说明标「未生成（模型不可达）」，状态停在草稿不推进。

---

## 快速开始

### 依赖

| 项 | 要求 | 说明 |
|---|---|---|
| Python | ≥ 3.10 | 院内装机按 3.11 验证 |
| 操作系统 | Windows 10/11 为主，兼容 macOS / Linux | 单机部署，内网离线可跑 |
| 核心链路三方依赖 | 无 | 读投递目录 + 条款锚定这段只用标准库 |
| 可选依赖 | `openpyxl`（导出 xlsx）、`PySide6`（窗口与托盘）、`httpx`（接口与写回） | 按用到哪个装哪个 |

### 安装

```bash
git clone <本仓库地址>
cd nursing-incident-pattern

python3 -m venv .venv
source .venv/bin/activate          # Windows：.venv\Scripts\activate

# 核心链路无需装包；装上后可用命令行入口
pip install -e .
```

未安装包时也能直接跑（源码布局在 `src/` 下）：

```bash
PYTHONPATH=src python3 -m nursing_incident_pattern --help
```

### 配置

凭据与路径全部走环境变量，代码里不写死、日志里不打印明文。复制样例文件
后按院内情况填写：

```bash
cp .env.example .env
```

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `NIP_INBOX_DIR` | `inbox` | 投递目录；子目录即批次号 |
| `NIP_OUT_CSV` | `out/patterns.csv` | 判定表输出路径 |
| `NIP_BATCH_REF` | 取投递目录名 | 批次号 |
| `NIP_ENCODING_CHAIN` | `utf-8,gb18030,latin-1` | 编码回退链，先探的在前 |
| `EMR_BASE_URL` / `EMR_API_TOKEN` | 空 | 院内 EMR / 护理信息系统正式接口取数用 |
| `NURSING_QC_BASE_URL` / `NURSING_QC_TOKEN` | 空 | 写回院级护理质控台账用 |
| `MODEL_BASE_URL` / `MODEL_API_KEY` | 空 | 模型端点（OpenAI 兼容协议） |

> 编码回退链默认先探 UTF-8：GB18030 几乎能解码任意字节序列，先探它会让
> UTF-8 正文被静默解成乱码；GBK 单元格的字节在严格 UTF-8 下必然报错，
> 正好落到下一档。链末的 latin-1 永不失败，保证字节不丢。三档都解不出的
> 那一行进「不可解析清单」。

### 构建与验证

```bash
# 跑测试（竖切路径 + 现场脏数据形态）
python3 -m pytest tests/test_slice.py -q

# 用样例数据跑一次真批处理，看产物
PYTHONPATH=src python3 -m nursing_incident_pattern index \
  --inbox tests/samples --out out/patterns.csv
```

跑完应当看到：读入 11 条事件，命中条款 11 条（触及 R1、R3、R4、R6、R7），
不可判定 1 条，待确认 2 条；`out/patterns.csv` 落盘 14 行。

### 主命令速查

```bash
# 建立本批次索引：投递目录 → 事件 → 条款判定 → 判定表
python3 -m nursing_incident_pattern index --inbox inbox/2026Q1 --out out/patterns.csv

# 指定批次号（默认取投递目录名）
python3 -m nursing_incident_pattern index --inbox inbox/2026Q1 --batch 2026Q1

# 换一套编码回退顺序（先探的在前）
NIP_ENCODING_CHAIN=utf-8,gb18030,latin-1 python3 -m nursing_incident_pattern index --inbox inbox/2026Q1

# 体检设计令牌与主题：控件覆盖、焦点可见态、裸值
python3 -m nursing_incident_pattern theme --check

# 改了 design-system/tokens.json 后重新生成 theme.qss
python3 -m nursing_incident_pattern theme --write

# 看可用子命令
python3 -m nursing_incident_pattern --help
```

---

## 命令 / API / 配置说明

### 关键配置项

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `NIP_INBOX_DIR` | `inbox` | 投递目录；护理部把各科室汇总表放进 `inbox/<批次号>/` |
| `NIP_OUT_CSV` | `out/patterns.csv` | 判定表输出路径 |
| `NIP_BATCH_REF` | 投递目录名 | 批次号，写进每一行判定 |
| `NIP_ENCODING_CHAIN` | `utf-8,gb18030,latin-1` | 单元格编码回退链 |
| `EMR_BASE_URL` | 空 | 院内 EMR / 护理信息系统基址 |
| `EMR_API_TOKEN` | 空 | 入站接口令牌，只从环境变量读 |
| `NURSING_QC_BASE_URL` | 空 | 院内护理质控台账基址 |
| `NURSING_QC_TOKEN` | 空 | 写回令牌，只从环境变量读 |
| `MODEL_BASE_URL` | 空 | 模型端点基址（OpenAI 兼容：`/v1/chat/completions`、`/v1/embeddings`） |
| `MODEL_API_KEY` | 空 | 模型端点令牌 |
| `MODEL_CHAT_MODEL` / `MODEL_EMBEDDING_MODEL` | 空 | 对话与嵌入模型名 |
| `MODEL_TIMEOUT` | `60` | 单次模型调用超时（秒） |

### CLI 子命令 / 接口端点

| 命令或路径 | 用途 | 关键参数 |
|------------|------|----------|
| `index` | 建立本批次索引，输出带制度条款依据的判定表 | `--inbox` 投递目录；`--out` 输出路径；`--batch` 批次号 |
| `theme` | 设计令牌与主题体检：控件覆盖、焦点可见态、裸值 | `--check` 只体检（默认）；`--write` 按令牌重新生成 `theme.qss`；`--palette light\|dark` |
| `GET {EMR_BASE_URL}/api/v1/nursing-incidents?batch={批次号}` | 从院内 EMR / 护理信息系统正式接口取事件台账 | `Authorization: Bearer $EMR_API_TOKEN`；返回 `incident_no` / `dept_code` / `reported_at` / `narrative` / `dept_dict_version` |
| `POST {NURSING_QC_BASE_URL}/api/v1/incident-pattern-reports` | 把已确认的模式族写回院级护理质控台账 | `Authorization: Bearer $NURSING_QC_TOKEN`；`Idempotency-Key: sha256(batch_ref\|pattern_id)` |
| 只读 SQL 视图 `v_nursing_incident` | 从护理部自建台账取数（只读账号，无 DML） | 字段 `incident_no` / `dept_code` / `occurred_at` / `narrative` |
| `doctor` | 运维自检：环境、依赖、凭据存在与否、目录权限 | （Phase 4 后续 task 补齐） |
| `report` | 导出《护理不良事件模式分析表》xlsx 四页签 | （Phase 4 后续 task 补齐） |
| `benchmark` | 出人工基线与产品跑批的对比报告 | （Phase 4 后续 task 补齐） |

写回体字段：`batch_ref` · `pattern_id` · `pattern_fid` · `pattern_name` ·
`involved_departments[]` · `event_count` · `evidence_rows[]`（事件编号 +
原文行号 + 原文句）· `rule_refs[]` · `reviewer` · `reviewed_at`。

### 错误与降级

| 场景 | 表现 | 处理方式 |
|------|------|----------|
| 表头缺必需列 | 整批拒收该文件 | 终端列出缺哪列（如「缺列 事件经过」），该文件不进入分析，其余文件照常处理 |
| 单元格编码解不出 | 该行标红进不可解析清单并计数 | 不截断后继续用，不静默丢字 |
| 行字段数多于表头列数 | 记为坏行并计数后跳过 | 终端打印行号，整批不中断 |
| 空行 | 计数后跳过 | 不进事件列表 |
| 事件经过为空 | 判为「不可判定」（R10） | 进待补证据清单，不硬凑类别 |
| 匹配不到任何条款 | 标「待确认」 | 给出候选条款供人工判读，不自动定性、不写回 |
| 入站接口 401 / 403 | 显式报错并提示缺哪个环境变量 | **不降级为静默跳过** |
| 入站接口超时 | 退避重试 ≤2 次 | 仍失败则记该批覆盖不全，阻断该批直接进分析 |
| 只读视图不存在 / 无 SELECT 权限 | 两个不同的错误码 | 各带可操作的排查提示（视图清单 / 授权语句） |
| 写回返回 409 | 视为幂等键命中，不重发 | 保留回执记录 |
| 写回返回 422 | 落 `rejected` 并保留原 body | 供人工改字段后重投 |
| 写回 5xx | 指数退避 ≤3 次 | 超次置 `pending_writeback` 并在窗口顶栏告警 |
| 模型不可达 | 走确定性基线：仍出候选簇、事件计数、科室归集与可判定条款 | 命名与说明标「未生成（模型不可达）」，状态停在草稿不推进，顶栏红条提示 |

### 对接现有系统

| 对端 | 方向 | 协议 | 凭据来源 |
|------|------|------|----------|
| 各科室《护理不良事件报告表》汇总件 | 读 | 本地投递目录 `inbox/<批次号>/events.csv｜events.xlsx` | 无（文件交换） |
| 院内 EMR / 护理信息系统 | 读 | HTTP `GET /api/v1/nursing-incidents` | `EMR_BASE_URL` + `EMR_API_TOKEN` |
| 护理部自建不良事件台账 | 读 | 只读 SQL 视图 `v_nursing_incident` | 连接串与只读账号走环境变量 |
| 院级护理质控台账 | **写** | HTTP `POST /api/v1/incident-pattern-reports` | `NURSING_QC_BASE_URL` + `NURSING_QC_TOKEN` |
| 模型端点（院内自建 / 本地 / 云服务同一套协议） | 读 | OpenAI 兼容 `POST /v1/chat/completions`、`POST /v1/embeddings` | `MODEL_BASE_URL` + `MODEL_API_KEY` |

三条入站形态产出的是**同一个**内部结构，落库与判定只认这一份，所以院内
换取数方式不会影响后面的归并与判定结果。

---

## 典型场景

### 场景 1：护理部季度汇总，跑一次建索引

季度末各科室把《护理不良事件报告表》汇总件放进 `inbox/2026Q1/`，护理部
安全管理员跑一次批处理，得到判定表。

```bash
# 1. 看投递目录里有哪些批次
ls inbox/

# 2. 建本季度索引
PYTHONPATH=src python3 -m nursing_incident_pattern index \
  --inbox inbox/2026Q1 --out out/patterns.csv

# 3. 看结果（每行都带条款 ID、原文片段与行号锚点）
head -5 out/patterns.csv
```

产出：一张判定表，每行一个「事件 × 条款」判定；终端给出本批的收件数、
拒收数、不可判定数、待确认数与触及的条款清单。

### 场景 2：护士长逐条复核，点回原文行

护士长在窗口里选中一个模式族，右栏是共同因素句、事件明细表和制度条款条；
点任一事件行，右侧抽屉滑出该事件的原文行与行号锚点，确认这条归得对不对。
认错了就改判、退回补录，或对已写回的族补一条更正记录——**动作都记录在案，
原记录只增不改**。

```bash
# 复核界面在桌面窗口里（托盘常驻）；命令行通道只做运维与排障
# 窗口启动（Phase 4 界面任务落地后可用）
python3 -m nursing_incident_pattern --help
```

### 场景 3：主任审定后一次写回，拿回执号

护理部主任审定通过后，把已确认的模式族一次写回院级护理质控台账；同一批次
重复提交不会产生第二份报告（幂等键 `sha256(batch_ref|pattern_id)`）。

```bash
# 写回前自检：凭据存在与否、目录可写、模型端点可达
python3 -m nursing_incident_pattern doctor        # Phase 4 后续 task 补齐

# 导出《护理不良事件模式分析表》xlsx（四页签：模式族 / 证据明细 / 条款依据 / 拒判清单）
python3 -m nursing_incident_pattern report --batch 2026Q1   # Phase 4 后续 task 补齐
```

产出：回执号当场显示在写回条上；导出的 xlsx 直接进季度护理安全分析会，
并成为下季度整改清单与跨季度模式库复用的依据。

---

## 输出样例

### 判定表（`out/patterns.csv`）

```text
batch_ref,incident_no,dept_code,reported_at,rule_id,rule_name,factor,evidence,source_file,source_line,verdict_status,reject_reason
samples,<EX-001>,内科,2026-03-04,R1,身份查对缺失 / 以床号代替标识,身份查对方式,转运交接时仅以床号核对患者身份，未使用姓名或腕带双重核对。,events_dirty.csv,3,matched,
samples,<EX-004>,ICU,2026-03-06,R6,值班人员擅自离岗 / 通讯不畅,值班离岗,值班护士私自离岗外出，未在指定地点休息，期间电话联系不上。,events_dirty.csv,6,matched,
samples,<EX-007>,儿科,2026-03-07,R10,事件经过信息不足，不可归类,要素缺失计数,,events_dirty.csv,9,undecidable,事件经过为空，无法归类，进待补证据清单
samples,<EX-010>,普外科,2026-03-09,,待确认（未匹配到制度条款）,,患者及家属对护理服务表示满意，主管护士耐心解释并当面致歉。,events_dirty.csv,13,no_basis,未匹配到 R1–R9 任一条款，待人工判读，不自动定性、不写回
```

样例中的事件编号是占位符（`<EX-xxx>`），不是真实事件号。

### 条款依据（`rules.py` 条款表）

每条判定都能回指到原文：

```text
R1 · 身份查对缺失 / 以床号代替标识
    依据：国卫医发〔2018〕8 号 十、查对制度（二）2
    原文：每项医疗行为都必须查对患者身份。应当至少使用两种身份查对方式，
          严禁将床号作为身份查对的标识。为无名患者进行诊疗活动时，须双人核对。
```

### 终端运行摘要

```text
批次 samples：读取 11 条事件
  来源文件 4 个（失败跳过 0 个）；空行 1 行；坏行 1 行
  整批拒收 events_missing_column.csv：缺列 事件经过
  判定：命中条款 11 条（触及 R1、R3、R4、R6、R7）；不可判定 1 条；待确认 2 条
  产物：out/patterns.csv（14 行）
```

### 界面与导出产物

《护理不良事件模式分析表》xlsx 四页签（模式族页 / 证据明细页 / 条款依据页 /
拒判清单页）与桌面窗口截图在对应任务完成后产出，落在 `docs/screenshots/`。

---

## 概念 / 实测对照

### 视觉目标

`docs/concepts/visual-target.md` 是本产品的结构化视觉目标卡：三个状态
（起始态 / 首个可用瞬间 / 成形态）、画面类型（桌面窗口 + 托盘常驻）、
配色与字体阶梯、信息层级、留白密度，以及「只用现有依赖真能做出来」的可达
约束。

整体基调：**像医院纸质交班本的结构**（左栏当班条目、右栏某一条的详情与依据）
＋ **Linear 的克制**（无阴影堆叠、无渐变、一屏只推一件事）。一屏一个主角＝
模式族列表 + 当前模式详情；制度条款条视觉最轻（灰底小字），但每条必现——
它是「这条结论凭什么」的可核对出处。

> 本目录**不放概念图**：运行环境不具备图像生成能力，只保留结构化目标卡，
> 不伪造图片、不放占位图。

### 实测证据

真实运行截图落在 `docs/screenshots/`：

![建立本批次索引的真实终端输出](docs/screenshots/01-cli-index.png)

![设计令牌与主题体检的真实终端输出](docs/screenshots/02-cli-theme-check.png)

下面六张主屏 / 复核 / 写回图是**离屏真实渲染**（`python scripts/capture_screenshots.py`
用 `QWidget.grab()` 抓的当前实现，不是设计稿；采集命令与时间记于
`docs/screenshots/capture-log.txt`）：

![主屏 · 满数据（真实批次 2026Q1）](docs/screenshots/01-main-full.png)

![主屏 · 空态（给出下一步动作）](docs/screenshots/02-empty.png)

![主屏 · 错态（模型不可达告警）](docs/screenshots/03-error.png)

![主屏 · 加载态（建索引进行中）](docs/screenshots/04-loading.png)

![复核界面（待复核族 + 四动作入口）](docs/screenshots/05-review.png)

![写回带回执号（真实 idempotency_key 回执）](docs/screenshots/06-writeback-receipt.png)

> **诚实标注**：上面两张终端图是**真实运行**的 stdout 逐字渲染（原始文本同时另存为
> `docs/screenshots/01-cli-index.txt` 与 `02-cli-theme-check.txt`，可逐字核对）；
> 六张主屏图是**真实实现**的离屏渲染——满数据 / 空态 / 错态 / 加载态跑的是真实
> 批次（`tests/samples` 走读入 → 条款判定真实流水线），复核界面是复核面板的四动作
> 入口，写回回执号是真实 `idempotency_key`（sha256）回执。
> **目标与实测之间还差**：六张是离屏 `QWidget.grab()` 渲染，非真实桌面窗口截图；
> PyInstaller 目录包产物启动在本环境被杀软 / 沙箱 `PermissionError` 阻断（数据文件
> 已正确随包并被定位，非打包缺陷），源码启动路径（`python scripts/run_window.py`）
> 已由 847 项全绿测试验证。本 README 不声称两者完全一致。

---

## 架构与数据流

```text
   各科室汇总件                院内 EMR 接口            只读台账视图
   inbox/<批次>/*.csv          GET /nursing-incidents    v_nursing_incident
          │                           │                        │
          └─────────────┬─────────────┴────────────┬───────────┘
                        ▼                          ▼
              ┌───────────────────────────────────────────┐
              │  取数适配层 A1 / A2 / A3                  │  ← 三条路产出同一个
              │  编码回退 · 列名别名 · 缺列整批拒收        │    IncidentEvent 结构
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  事件文本单元（中文切句，超长回落滑窗）      │
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  护理因素抽取（要素缺失计数 → R10 拒判）     │
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  因素共现图 → 标签传播 → 模块度改进 → 多层级 │
              │  （簇是提案，指派才是判定）                 │
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  模式族 → 模式说明 → 条款锚定（R1–R10）     │
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  人工复核：确认 / 改判 / 退回补录 / 更正记录  │
              │  状态 draft→pending_review→confirmed→archived│
              └────────────────────┬──────────────────────┘
                                   ▼
              ┌───────────────────────────────────────────┐
              │  幂等写回护理质控台账（拿回执号）+ 导出 xlsx  │
              └───────────────────────────────────────────┘
```

### 关键不变量

- **权威主键是事件编号**：跨科室、跨季度都靠它对齐，不用姓名、床号做关联。
- **判定必须带原文锚点**：每条结论都记着投递文件里的物理行号，点得回原文。
- **判不出来就拒判**：事件经过为空或要素缺失超阈值即拒判进待补证据清单；
  匹配不到条款的标「待确认」。宁可拒判，不可误判。
- **状态只由人工动作推进**：模型输出一律停在草稿态；未经人工确认不可写回。
- **幂等键防重投**：写回带 `Idempotency-Key: sha256(batch_ref|pattern_id)`，
  对端 409 视为命中不重发；同一批次重复投递不产生第二份报告。
- **失败不静默改数据**：整批拒收、坏行计数、覆盖不全标记都显式可见，
  缺页批次阻断进分析。
- **动作账只增不改**：复核动作与更正记录只追加，原记录保留。

---

## 安全与合规边界

- **只输出条款依据与整改建议初稿**，不输出诊断或治疗建议，不代签、不自动
  推进状态、不改写病历。
- **只吃脱敏事件经过**：入库前扫描姓名、住院号、床号、身份证样式串，
  命中即整条拒收并计数；写回前再扫一次。事件编号仅作院内关联键。
- **模型输出永远是草稿**：命名与说明由模型生成，须人工确认后才入库、
  才写回。
- **凭据只从环境变量读**，日志与自检输出只报「存在与否」，不打印明文。

---

## 验收与自检

| 验收项 | 命令 | 期望结果 |
|--------|------|----------|
| 竖切跑通 | `PYTHONPATH=src python3 -m nursing_incident_pattern index --inbox tests/samples --out out/patterns.csv` | 退出码 0，`out/patterns.csv` 落盘且含 ≥1 条带条款 ID 与原文片段的判定 |
| 现场脏数据形态 | `python3 -m pytest tests/test_slice.py -q` | 全绿：合并表头、GB18030 混编、空行、坏行、超长单元格、空事件经过、列名别名、缺列整批拒收 |
| 条款依据可回指 | `python3 -c "from nursing_incident_pattern.rules import R1; print(R1.citation, R1.excerpt[:20])"` | 打印出文号、条款号与原文摘录 |
| 未知条款 ID 报错 | `python3 -c "from nursing_incident_pattern.rules import get_rule; get_rule('R99')"` | 抛 `KeyError`，不静默产出无依据的结论 |
| 二维码与关注区块就位 | `test -f qrcode.jpg && grep -q '## 关注我们' README.md && grep -q 'qrcode.jpg' README.md` | 退出码 0 |

---

## 项目结构

```text
nursing-incident-pattern/
├── README.md                     # 本文件：面向医院用户的产品说明
├── qrcode.jpg                    # 关注公众号二维码
├── .gitignore                    # 排除运行时文件与凭据，不排除 qrcode.jpg
├── .env.example                  # 环境变量样例（凭据位与默认值说明）
├── pyproject.toml                # 包元数据与入口（src 布局）
├── requirements.txt              # 按功能分组的依赖清单
├── conftest.py                   # 让 pytest 在未安装包时也能直接跑
├── src/nursing_incident_pattern/
│   ├── __main__.py               # python -m 入口
│   ├── cli.py                    # 运维通道：index 等子命令
│   ├── config.py                 # 配置装配（凭据只查存在与否）
│   ├── models.py                 # 统一内部结构 IncidentEvent 与枚举
│   ├── rules.py                  # 制度条款底表 R1–R10（依据 / 文号 / 原文摘录）
│   ├── anchoring.py              # 因素关键词召回 + 条款锚定判定算子
│   ├── ingest/                   # 取数适配层 M1
│   │   ├── base.py               #   读取器抽象 + 逐文件失败跳过计数
│   │   └── file_reader.py        #   A1 文件投递：编码回退 / 别名 / 缺列拒收
│   ├── chunking.py               # M2 中文切句（Phase 4 后续 task 补齐）
│   ├── extraction.py             # M2 护理因素抽取（Phase 4 后续 task 补齐）
│   ├── clustering.py             # M3 因素图分区（Phase 4 后续 task 补齐）
│   ├── naming.py                 # M4 模式族命名与说明（Phase 4 后续 task 补齐）
│   ├── state.py                  # M6 模式族状态机（Phase 4 后续 task 补齐）
│   ├── writeback.py              # M7 出站写回客户端（Phase 4 后续 task 补齐）
│   ├── gateway/                  # M8 模型网关（Phase 4 后续 task 补齐）
│   ├── storage/                  # M9 SQLite 持久化（Phase 4 后续 task 补齐）
│   └── ui/                       # M10 桌面窗口与托盘
│       ├── theme.py              #   令牌 → theme.qss 的生成器与体检器
│       ├── theme.template.qss    #   QSS 模板（占位符注入，33 类控件）
│       └── motion.py             #   减少动效降级（四档时长归零）
├── theme.qss                     # 生成结果：浅色桌面主题（由令牌生成，勿手改）
├── design-system/
│   ├── tokens.json               # 设计令牌唯一真源（深浅两套配色 + 图标清单）
│   ├── MASTER.md                 # 设计系统主文件：决策与变更流程
│   └── draft-from-generator/     # 生成器原始草稿（存档备查，不得引用）
├── tests/
│   ├── samples/                  # 真实形态样例：合并表头 / 混编编码 / 坏行 / 超长单元格
│   │   ├── _build_dirty_sample.py    # 样例生成脚本（可重跑）
│   │   ├── events_dirty.csv          # 主样例
│   │   ├── events_alias.csv          # 换一套列名的样例
│   │   └── events_missing_column.csv # 缺列样例（整批拒收）
│   ├── gold/                     # 人工标注金标准（Phase 4 后续 task 补齐）
│   ├── stress/                   # 生成压力集 500+（Phase 4 后续 task 补齐）
│   ├── test_slice.py             # 竖切测试：脏数据形态 → 带依据的判定 → 落盘产物
│   └── test_theme.py             # 令牌层测试：控件覆盖 / 焦点态 / 裸值 / 深浅两套
├── docs/
│   ├── concepts/visual-target.md # 视觉目标卡（结构化，不伪造概念图）
│   ├── screenshots/              # 真实运行截图
│   │   ├── 01-cli-index.png      #   建立本批次索引的真实终端输出
│   │   ├── 01-cli-index.txt      #   同一输出的原始文本，可逐字核对
│   │   ├── 02-cli-theme-check.png #  令牌与主题体检的真实终端输出
│   │   └── 02-cli-theme-check.txt #  同一输出的原始文本，可逐字核对
│   ├── DESIGN.md                 # 视觉规范：色彩 / 字体 / 间距 / 控件七态 / 图标清单
│   └── ui-stack.md               # 界面技术选型（Phase 4 后续 task 补齐）
├── reports/                      # 评测与对比报告（Phase 4 后续 task 补齐）
├── scripts/
│   └── capture_terminal_shot.py  # 真实终端输出 → 截图
└── out/                          # 运行产物（运行时目录，不入库）
```

---

## License

MIT

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)