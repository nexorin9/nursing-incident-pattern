# 院内装机步骤（护理不良事件模式分析）

本系统以**桌面常驻窗口**为现场入口（护士长/护理部主任日常复核用），CLI 仅作
运维通道（信息科建索引/排障用）。两条安装路径：**目录包**（推荐，无需 Python
环境）与**源码 + venv**（信息科排障/二次开发用）。

---

## 路径一：目录包（推荐 · 业务科室）

信息科把打包好的目录包拷到科室电脑，双击可执行文件即用，**不需要装 Python**。

1. 拿到目录包 `护理不良事件模式分析/`（PyInstaller 目录模式产物，见
   `nip-window.spec`；含 Qt 插件与 Lucide 图标资源，非单文件）。
2. 双击 `护理不良事件模式分析.exe` 起主窗口。
3. 首次使用：把各科室《护理不良事件报告表》CSV 放进**投递目录**
   （默认 `./inbox`，子目录即批次号），点「建立本季度索引」。
4. 若单位杀软拦截：把目录包加入白名单（目录包比单文件 exe 更易过白名单，
   这是不用单文件模式的原因之一）。

> 目录包由信息科在联网构建机上打包：`pyinstaller --clean nip-window.spec`，
> 产物在 `dist/护理不良事件模式分析/`，整目录拷贝分发。

---

## 路径二：源码 + venv（信息科 · 排障/二次开发）

### 1. 环境要求

- Python **3.10 及以上**（开发用 3.11）。
- 依赖：`PySide6`（窗口）、`httpx`（模型/写回外发）、`openpyxl`（xlsx 导出）、
  `numpy`（向量索引）、`pytest`（测试）。离线内网用院内 PyPI 镜像或预装 wheels。

### 2. 建虚拟环境并装依赖

```bash
# Windows
python -m venv .venv
.venv\Scripts\activate
# Linux / macOS
python3 -m venv .venv
source .venv/bin/activate

pip install -e .
```

`pip install -e .` 会装好控制台命令 `nursing-incident-pattern` 与窗口入口。

### 3. 配置（凭据一律环境变量，代码不写死）

复制 `.env.example` 为 `.env`，按院内实际情况填写（**只填名字与值，不要把
值写进代码或提交到仓库**）：

| 变量 | 用途 | 是否必填 |
|------|------|----------|
| `NIP_INBOX_DIR` | 投递目录（科室汇总表落这里） | 否（默认 `inbox`） |
| `NIP_OUT_CSV` | 判定表输出路径 | 否（默认 `out/patterns.csv`） |
| `NIP_BATCH_REF` | 批次号（留空取投递目录名） | 否 |
| `NIP_ENCODING_CHAIN` | 编码回退链（默认 `utf-8,gb18030,latin-1`） | 否 |
| `EMR_BASE_URL` / `EMR_API_TOKEN` | 院内 EMR/护理信息系统正式接口（只读） | 对接时必填 |
| `NURSING_QC_BASE_URL` / `NURSING_QC_TOKEN` | 出院外质控端写回接口 | 写回时必填 |
| `MODEL_BASE_URL` / `MODEL_API_KEY` / `MODEL_NAME` | OpenAI 兼容模型端点（语义判定/命名） | 用模型时必填 |
| `NIP_VIEW_*` | Oracle 护理视图只读账号（数据库视图通道） | 视图通道时必填 |

### 4. 自检与冒烟

```bash
nursing-incident-pattern doctor          # 逐项自检（密钥只报存在与否，无明文）
bash scripts/verify.sh                   # 端到端验证五段（安装/配置/doctor/冒烟/测试）
```

### 5. 起窗口 / 跑批

```bash
# 桌面窗口（现场入口）
python scripts/run_window.py
# 或打包后的目录包 exe

# CLI 运维通道（信息科）
nursing-incident-pattern index --inbox inbox --out out/patterns.csv   # 建索引
nursing-incident-pattern report --inbox inbox                          # 运行摘要
nursing-incident-pattern benchmark                                     # 判定内核基准
```

---

## 数据与安全边界

- **凭据只从环境变量读**：代码、日志、doctor 输出、审计表均不打印明文密钥。
- **脱敏**：建索引时原文片段经脱敏扫描（身份证/住院号/床号/姓名锚定模式），
  被拒收的事件不进分析、不进证据抽屉。
- **状态只由人工动作推进**：模式族状态机（draft→pending_review→confirmed→…）
  的每一步都落人工动作账；模型输出不得直接推进状态。
- **不诊断、不代签**：整改建议只作草稿，须护士长与护理部主任人工确认后写回。
- **金标准与压测分离**：`tests/gold/`（60 例人工标注）是判得对的唯一证据；
  `tests/stress/`（500 条）只用于性能测量，不用于准确性声明。

---

## 常见问题

| 现象 | 处理 |
|------|------|
| `doctor` 报凭据失败 | 外部对接（EMR/质控端/模型/视图）凭据未配置；本地建索引不需要，按上表填 `.env` |
| 建索引报「覆盖不全」 | 有缺页未取到；人工核对缺页后重取，或加 `--allow-incomplete` 显式继续 |
| 模型不可达告警 | 命名/说明降级为「未生成（模型不可达）」，状态停 draft；核对 `MODEL_BASE_URL` 后重试 |
| 写回 pending_writeback | 退避超次，报告未写出；核对质控端与凭据后人工重试写回 |
| 窗口打不开（目录包） | 杀软拦截 → 加白名单；或改用源码 + venv 路径 |

更多排障见 `docs/DESIGN.md` 与 `uis/UI_BASELINE.md`。
