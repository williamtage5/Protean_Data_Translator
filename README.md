<p align="center">
  <img src="figures/Protean_logo.png" alt="Protean Logo" width="140" />
</p>

<h1 align="center">Protean · Data Translator</h1>

<p align="center">
  <strong>AI 辅助沉淀、生产零 AI 固定运行的本地智能数据格式转换工作台</strong>
</p>

<p align="center">
  将不同数据源、行情系统、数据库或回测框架之间的结构差异，通过 <strong>Agent 交互对齐 + 本机隔离验收</strong>，沉淀为<strong>可复用、可版本化、纯标准库、零 AI 固定运行</strong>的本地 Python 转换器。
</p>

---

## 核心特性

- **统一本地离线 Web 工作台**：`python -m data_translator ui` 一键启动本地工作台（默认 `http://127.0.0.1:8765/`），内嵌实时 PTY 终端与试跑测试台，无需外网 CDN、无需 Docker。
- **原生 Codex CLI + 多模型热切换**：默认驱动本机原生 Codex CLI（自动加载项目 Skill 与授权源项目目录），也可随时通过配置文件或界面下拉框切换 DeepSeek / OpenAI-compatible 中转站 / 内置轻量终端。
- **傻瓜式投料区 & 自动归档**：只需把原始样例与取数脚本直接放进 `inbox/pending/input/`、`inbox/pending/output/` 和 `inbox/pending/需求.md`，入库后自动按 `<输入ID>_2_<输出ID>` 归档至 `inbox/processed/` 并重置空投料区。
- **三层去重与 Schema 资产库**：入库前自动执行文件哈希查重、记录重合检测与 Schema 结构相似性识别；发现已有或高度相似格式时立即暂停提示，避免重复造轮子。
- **三步人工对齐闭环**：转换 Agent 在写代码前严格执行 **① 全部字段与含义确认 → ② 映射表与缺失字段推荐策略确认 → ③ 完整契约与验收方案终审**，拒绝“黑盒瞎猜”。
- **本机子进程隔离验收 + 生产零 AI**：候选代码在独立 Python 子进程（`python -I -B`）中跑通冒烟测试、边界检查、不可变性/确定性验证与性能校验后方可落盘；生产环境调用 `runtime.translate()` 绝不触发 AI。

---

## 整体工作流

```text
  inbox/pending/ (input/ + output/ + 需求.md)
        │
        ▼  ① 资料入库（整理 Agent）
        │  · 哈希查重 & Schema 相似性检测
        │  · 实测取数脚本 & 抽取 schema.json
        │  · 自动归档至 inbox/processed/<source>_2_<target>/
        ▼
  examples/（已登记格式库：样例 + schema.json + 取数脚本）
        │
        ▼  ② 转换生成（转换 Agent）
        │  · Step 1: 逐字段确认输入/输出业务含义
        │  · Step 2: 确认字段映射与缺失字段默认值/边界规则
        │  · Step 3: 终审完整方案 → 编写代码 → 本机子进程冒烟与稳定性验收
        │  · 人工批准后发布到版本化目录
        ▼
  converters/<source>_2_<target>/（纯 Python 固定转换器，支持多版本回滚）
        │
        ▼  ③ 资产与试跑 / 生产调用（零 AI）
           · Web 端「③ 试跑测试台」贴 JSON 实时验证
           · 业务代码调用 runtime.translate() 或直接 import convert
```

---

## 快速开始

### 1. 环境准备与安装

要求 **Python 3.11+**（推荐创建独立虚拟环境）：

```powershell
# 克隆并进入项目目录
cd data_translator

# 创建并激活虚拟环境（示例：Windows PowerShell）
python -m venv .state\venv
.\.state\venv\Scripts\Activate.ps1

# 安装本项目（可编辑模式）
python -m pip install -e . --no-build-isolation

# 安装本地 Web 工作台与多格式数据探查依赖
python -m pip install fastapi "uvicorn[standard]" websockets pywinpty rich pandas openpyxl pyarrow pytest
```

> **提示**：如果你希望使用原生 Codex CLI 引擎（默认推荐），请确保本机已安装 `codex` CLI 且在 `PATH` 中可用；如仅使用 DeepSeek 或其他 OpenAI-compatible API，内置轻量终端引擎可直接运行，无需安装 Codex CLI。

运行内置合成示例与单元测试，确认环境正常：

```powershell
python -m data_translator demo
python -m pytest -q
```

### 2. 配置大模型连接

在项目目录下创建 `config/model.local.toml`（该文件已加入 `.gitignore`，不会被提交到 Git）：

```toml
default_profile = "ppchat"

[profiles.ppchat]
provider = "api"
base_url = "https://your-relay-host/v1"
model = "gpt-6.1-sol"
api = "responses"
api_key = "sk-xxxxxxxxxxxxxxxx"

[profiles.deepseek]
provider = "api"
base_url = "https://api.deepseek.com/v1"
model = "deepseek-chat"
api = "chat_completions"
api_key = "sk-xxxxxxxxxxxxxxxx"

[profiles.codex]
provider = "codex"
```

也可以不写死 `api_key`，改用环境变量 `DATA_TRANSLATOR_API_KEY`（以及其他 `DATA_TRANSLATOR_*` 变量）覆盖同名配置。

### 3. （可选）配置参考源项目路径

如果取数脚本依赖其他本地工程的代码或数据库，可在 `references/取数项目地址.txt` 中写明这些源项目的只读路径。Agent 启动时会自动将其作为只读参考目录挂载，方便核对原始字段口径或实测取数。

---

## 详细使用指南（推荐：本地 Web 工作台）

### 启动工作台

- **Windows 一键启动**：直接双击项目根目录下的 `start_ui.bat`；
- **命令行启动**：

```powershell
python -m data_translator ui
```

启动后浏览器会自动打开 `http://127.0.0.1:8765/`（常用参数：`--port 8765`、`--no-browser`）。

工作台布局分为两部分：
- **顶部栏**：显示两个 Agent 的实时运行状态、**模型 Profile 切换**、**引擎切换**（自动 / 原生 Codex CLI / 内置轻量终端）、**「已有格式」**弹窗（随时查阅全部已入库 Schema 与样例）、**「刷新」**与**「使用指南」**。
- **左侧三步导航 + 右侧三标签工作区**：右侧可在 `① 整理 Agent 终端`、`② 转换 Agent 终端` 与 `③ 试跑测试台` 之间自由切换。

---

### 第 1 步：投递资料并入库（① 资料入库）

1. **放入原始资料**：直接向 `inbox/pending/` 投放文件（无需自建子文件夹）：

   ```text
   inbox/pending/
   ├── input/        # 放入输入侧的原始样例（JSON/JSONL/CSV/Excel/Parquet）及取数脚本（.py）
   ├── output/       # 放入输出侧的原始样例及取数脚本（仅登记单一格式时可留空）
   ├── pairs.json    # （可选）已确认成对的 [{"input": {...}, "output": {...}}] 样例
   └── 需求.md        # 按 inbox/_template/需求.md 模板填写输入/输出格式 ID 与业务说明
   ```

   `需求.md` 核心需要写清楚：
   - 输入格式 ID（如 `ddb.cffex.depth@1`）与输出格式 ID（如 `rates.cffex.depth@1`）；
   - 是否需要 Agent 实测运行取数脚本，以及测试参数（如 `trade_date`、`limit=5`）；
   - 需要关注的特殊业务口径或源项目参考路径。

2. **启动整理 Agent**：
   - 在 Web 工作台左侧切到 **「1 资料入库」**，点击右上角 **「刷新」**，下方会出现待整理批次卡片；
   - 点击 **「开始整理 / 注册」**，右侧 `① 整理 Agent 终端` 会实时启动 AI；
   - Agent 会先做哈希查重与 Schema 相似性比对：若发现格式已存在或高度重合，会立即暂停并在终端里向你汇报，由你决定是复用、补充资料还是新建版本；
   - 若包含取数脚本，Agent 会在你确认后实测取数并保存最多 5 条验证记录；
   - 确认入库后，格式正式登记进 `examples/`，`inbox/pending/` 会自动按 `<输入ID>_2_<输出ID>` 归档到 `inbox/processed/` 并重置为空目录，方便下一次投料。

---

### 第 2 步：交互对齐并生成转换器（② 转换生成）

1. 切到左侧 **「2 转换生成」**，在下拉框中选择已登记的 **输入格式 (Source)** 和 **输出格式 (Target)**（也可以直接点击下方的 **「快捷推荐对」** 一键填入刚刚归档的格式对）。
   - 不确定已有格式字段时，可随时点击顶栏 **「已有格式」** 弹窗查看全部格式与完整 Schema。
   - 如已有成对验收样例，可填写 `pairs.json` 路径；如需更新已有转换器，勾选 `--update`。
2. 点击 **「启动转换 Agent」**，右侧切到 `② 转换 Agent 终端`，AI 将严格按 **三步确认流** 与你交互（直接点击终端区域即可键入、粘贴回复）：
   - **第一步（字段盘点）**：分别列出输入和输出的全部字段、类型、示例值及推断的业务含义，等待你纠正或补充；
   - **第二步（映射与边界）**：整理明确映射表，以及缺失/不确定字段的推荐默认值、空值、精度、时间格式等处理策略，等待你确认；
   - **第三步（完整方案终审）**：输出完整的转换契约与验收清单，经你最终确认后才开始编写 `convert(record)`。
3. **自动验收与落盘**：
   - Agent 编写纯标准库 `convert(record)`（允许顶层字面量常量表，支持 1-to-1、1-to-N 返回 `list[dict]` 以及过滤返回 `None`）；
   - 自动在隔离的本机 Python 子进程中跑通冒烟试转、边界用例、输入不可变性、确定性与 200 条吞吐校验；
   - 全部通过后展示完整代码与验收报告，等你确认后正式发布到 `converters/<source>_2_<target>/`。

---

### 第 3 步：资产管理与零 AI 试跑（③ 资产与试跑）

1. 切到左侧 **「3 资产与试跑」**，右侧会自动切到 **「③ 试跑测试台」**（随时可与两个 Agent 终端标签页切换）。
2. 点击任意已发布转换器的 **「试跑测试」**，在左侧输入面板点 **「填入格式样例」**（或粘贴任意 JSON / JSON 数组），再点 **「试跑转换」**：
   - 底层直接执行纯本地 `data_translator.runtime.translate()`，**零 AI 调用、毫秒级返回**；
   - 右侧支持 **JSON 视图** 与 **字段表格视图** 自由切换，直观核对每一个输出字段。
3. 在左侧卡片中还可以随时 **查看转换器源码与字段映射**，或将多版本转换器 **切换 / 回滚** 到任意历史版本。

---

## 在生产代码中调用（零 AI 固定态）

所有已发布转换器都是标准的本地 Python 模块。生产集成提供两种入口，**绝不触发任何 AI 调用**：

### 方式一：按格式对动态路由（推荐）

```python
from data_translator.runtime import translate

# 单条记录转换（支持 1-to-1、1-to-N 或返回 None 过滤）
record = {"person_id": "42", "name": "Lin", "postal_code": "00123"}
outputs = []
translate("demo.person.flat@1", "demo.person.nested@1", record, on_data=outputs.append)

# 批量迭代器流式转换（按顺序同步回调，出错精确报告 0-based 索引）
translate("demo.person.flat@1", "demo.person.nested@1", records_iter, on_data=handle_row)
```

> 如需在代码中显式指定外部资产根目录，可设置环境变量 `DATA_TRANSLATOR_HOME`。按格式对查无匹配时抛出 `ConverterNotFoundError`。使用 `Translator.translate(..., mode="strict")` 同样保证严格只走已发布固定代码。

### 方式二：直接导入已发布转换器函数

```python
# 导入当前生效版本
from converters.person_flat_to_nested import convert

result = convert({"person_id": "42", "name": "Lin", "postal_code": "00123"})

# 或锁定具体历史版本（如 v1）
from converters.person_flat_to_nested.versions.v1.converter import convert as convert_v1
```

---

## 命令行模式（CLI 速查）

除 Web 工作台外，所有能力均支持纯命令行操作：

```powershell
# 启动本地离线 Web 工作台
python -m data_translator ui

# 查看已配置的模型 Profile
python -m data_translator profiles

# 单独启动整理 Agent / 转换 Agent（默认拉起原生 Codex CLI）
python -m data_translator organize pending
python -m data_translator convert-agent "source.fmt@1" "target.fmt@1" --evidence-file pairs.json

# 指定模型或切换内置轻量终端引擎
python -m data_translator organize pending --profile deepseek
python -m data_translator convert-agent "source.fmt@1" "target.fmt@1" --engine builtin

# 一键同时弹出两个独立命令行窗口
python -m data_translator agents --batch pending --source "source.fmt@1" --target "target.fmt@1"

# 资产盘点与底层命令
python -m data_translator examples           # 列出已登记数据格式
python -m data_translator schemas            # 查看各格式 Schema 摘要
python -m data_translator pairs              # 列出已发布转换对与生效版本
python -m data_translator verify "source.fmt@1" "target.fmt@1" --evidence-file pairs.json
python -m data_translator activate "source.fmt@1" "target.fmt@1" 1   # 切换/回滚至 v1
```

---

## 目录结构

```text
data_translator/
├── figures/                  # 项目 Logo 与文档配图
│   └── Protean_logo.png
├── config/                   # 本地模型连接配置（model.local.toml 已 gitignore）
├── inbox/
│   ├── _template/            # 需求.md 填写模板
│   ├── pending/              # 投料区（直接放 input/、output/、需求.md，已 gitignore）
│   └── processed/            # 入库后自动按 <source>_2_<target> 归档（已 gitignore）
├── examples/                 # 已登记格式资产库（样例、schema.json、已验证取数脚本）
├── converters/               # 已发布转换器资产库（catalog.json + 多版本 Python 模块）
├── references/               # 供 Agent 只读查阅的业务参考资料与源项目路径清单
├── .agents/skills/           # Codex CLI 专用 Skill（register-example / generate-converter）
├── src/data_translator/      # 框架源码（CLI、Web 工作台、PTY 管理、查重、隔离验收、运行时）
└── tests/                    # 单元测试与 UI / WebSocket 端到端测试
```

---

## 发布到 GitHub 前的检查清单

项目 `.gitignore` 已默认忽略以下敏感/本地运行文件：
- `config/model.local.toml`（含 API Key）
- `.state/`（虚拟环境、本地会话日志与审查临时文件）
- `inbox/pending/*` 与 `inbox/processed/*`（原始业务数据投料与归档）

在执行 `git push` 前，仍建议检查一次：
1. `git status` 确认没有意外追踪含密钥或内部敏感行情数据的文件；
2. `references/取数项目地址.txt` 中如包含本机绝对路径或内部目录名，按需清理或脱敏后再提交。
