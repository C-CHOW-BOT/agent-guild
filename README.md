# Agent Guild

*Standalone, zero-dependency multi-agent co-evolution harness — Builder, Judge, Scout, Planner, and any custom role you add.*

[中文说明](README.md) · [English](README.en.md) · [架构详解](docs/architecture.md) · [扩展更多角色](docs/custom-roles.md) · [接入各类模型与 CLI](docs/backends.md) · [踩坑总结](docs/lessons-learned.md)

**Agent Guild** 是一个独立可运行的开源多 Agent 工程协作框架（纯 Python 3.10+，核心零第三方依赖）。它不是只绑两个机器人聊天的玩具，而是一套面向真实研发交付的 **N-Agent 协作与共进化闭环**：

- **不只两个 Agent**：默认内置 **Builder（干活）**、**Judge（独立异家评审）**、**Scout（只读巡检与探查）** 和可选 **Planner（前置拆解）**，通过 `roles/<name>/role.json` 可随时扩展第 5、第 N 个自定义角色（如 `security`、`docs`、`qa`）。
- **真正独立可运行**：不依赖任何私有仓库或特定厂商原型，一条 `agent-guild demo` 即可在离线环境跑通 4-Agent 端到端闭环（含故意植入缺陷 → 巡检报 Gap → 评审 64 分打回返工 → 修复复评 96 分通过 → Gap 自动结单 → 夜间复盘更新记忆）。
- **可插拔执行后端**：支持 **Claude Code CLI**、**Codex CLI**、**Gemini CLI**、**DeepSeek Harness (`dsh`)**、任意 **OpenAI 兼容 / Anthropic HTTP 接口**，以及自定义 Shell 脚本与内置 `mock` 仿真器。
- **不死循环的返工状态机**：五维 100 分评审、P0/P1 一票否决；返工不硬卡固定轮数，靠三条硬停机条件收敛（达标通过 / 返工后分数未涨 / 需要人拍板或无可执行修改项）。
- **永久编号缺口台账与门禁**：`GAP-XXXX.json` 一缺陷一文件、文件锁原子写、防软链接；发版/交付门禁在有未清零 P0/P1 或文件损坏时自动阻断（退出码 2/3）。
- **有上限记忆与夜间复盘**：`MEMORY.md`（上限 250 行）+ `playbook.md`（上限 40 条）+ `CHANGELOG.md`；定时读取过去 24 小时工单与评分账本，只更新记忆不碰代码。
- **内置本机 Web 控制台与 REST API**：仅监听 `127.0.0.1`，支持本机收件箱派单、GitHub Webhook（HMAC-SHA256 验签）、实时看板与一键解决 Gap。

## 架构总览

```mermaid
flowchart TB
  IN["CLI / 本机 HTTP Inbox / GitHub 轮询与 Webhook"] --> Q["SQLite 工单队列 + 独立工作目录 / Git Worktree"]
  Q --> P["Planner（可选）<br/>拆解验收标准"]
  P --> B["Builder（干活）<br/>写代码 / 修问题 / 不自审不自合"]
  B --> S["Scout（只读巡检）<br/>受限沙箱 · 发射 guild-gap 标记"]
  S --> G["永久编号缺口台账<br/>GAP-XXXX.json + 零 P0/P1 门禁"]
  S --> J["Judge（独立评审）<br/>异家模型 · 五维 100 分 + P0/P1 否决"]
  J -->|"未过且涨分"| B
  J -->|"通过且过红线门禁"| DONE["交付 / 人工或门禁合入"]
  J -->|"分数没涨 / 需人拍板 / 空清单"| HUMAN["停机升级给人"]
  J --> SC["评分账本 scores.jsonl"]
  SC --> D["夜间复盘 agent-guild dream"]
  G --> D
  D -.-> M["有上限记忆<br/>MEMORY.md + playbook.md"]
  M -.-> B
  M -.-> J
```

## 内置角色与扩展方式

| 角色 | 能力类型 (`capability`) | 权限边界 | 默认职责 |
|---|---|---|---|
| `builder` | `build` | 可写工单目录与专属分支，禁止自审与自合 | 调查、写代码、开 PR、按评审意见返工 |
| `judge` | `review` | 只读核对、不替 Builder 改代码、可授权合入 | 亲自核对交付物、五维打分、记录 Gap、控制返工与停机 |
| `scout` | `audit` | 只读沙箱（命令拦截 + 禁 `git push`） | 预检、调研、巡检，通过 `<!-- guild-gap: {...} -->` 上报问题 |
| `planner` | `plan` | 只读 | 开工前把模糊需求拆成可验证验收清单（可选阶段） |
| 任意自定义角色 | `custom` / 上述任意 | 在 `roles/<name>/role.json` 声明 | 用一条命令新增，例如 `security`、`docs`、`qa` |

新增第 5 个角色只需一行：

```bash
agent-guild roles add security --workspace .guild --capability audit --readonly --backend claude --model claude-sonnet-4 --add-to-pipeline
```

## 30 秒快速开始

需要 Python 3.10+，无需安装任何第三方依赖：

```bash
git clone https://github.com/C-CHOW-BOT/agent-guild.git
cd agent-guild

# 方式 A：直接运行（零安装）
PYTHONPATH=src python3 -m agent_guild demo --workspace /tmp/guild-demo

# 方式 B：以可编辑包安装获得 `agent-guild` 命令
pip install -e .
agent-guild demo --workspace /tmp/guild-demo
```

`demo` 会自动初始化 4-Agent 工作区（`planner -> builder -> scout -> judge`），并跑通一次完整的多轮返工演练：
1. 第 1 轮：`builder` 故意交付一份带 `TODO: verify` 的草稿 → `scout` 只读巡检写入 `GAP-0001`（P1）→ `judge` 打出 **64/100** 并触发返工。
2. 第 2 轮：`builder` 按 `must_fix` 修复交付物 → `scout` 核验零缺陷 → `judge` 打出 **96/100** 通过并自动结单 `GAP-0001` → 门禁放行。
3. 自动执行一次 `dream` 复盘并校验记忆上限。

### 启动本机 Web 控制台

```bash
agent-guild serve --workspace /tmp/guild-demo --port 8780
# 打开浏览器访问 http://127.0.0.1:8780/
```

如需给 API 加本地 Bearer 鉴权（自动生成 `0600` 口令文件）：

```bash
agent-guild serve --workspace /tmp/guild-demo --port 8780 --require-token
```

## 接入真实模型与编程 Agent

初始化你自己的工作区后，修改 `<workspace>/guild.json` 的 `role_overrides` 或各角色下的 `roles/<name>/role.json`（完整示例见 [examples/guild.example.json](examples/guild.example.json) 与 [docs/backends.md](docs/backends.md)）：

- **Claude Code CLI**：`{"kind": "claude", "model": "claude-opus-4-1", "vendor": "anthropic"}`
- **Codex CLI**：`{"kind": "codex", "model": "o4-mini", "vendor": "openai"}`
- **Gemini CLI**：`{"kind": "gemini", "model": "gemini-2.5-pro", "vendor": "google"}`
- **OpenAI 兼容接口（含 DeepSeek / OpenRouter / Ollama / vLLM）**：`{"kind": "openai", "model": "deepseek-chat", "base_url": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY"}`
- **Anthropic HTTP 接口**：`{"kind": "anthropic", "model": "claude-sonnet-4-20250514", "api_key_env": "ANTHROPIC_API_KEY"}`
- **DeepSeek Harness (`dsh`)**：`{"kind": "dsh", "model": "..."}`（另提供 `agent_guild.dsh_bridge` 适配独立 `dsh-superagent` 实例）
- **任意自定义脚本**：`{"kind": "shell", "command": ["python3", "my_agent.py"]}`

强烈建议给 `builder` 和 `judge` 配置**不同厂商**的模型，避免两边同时踩进同一个盲区；运行 `agent-guild doctor` 会检查当前是否满足异家评审。

## 常用命令一览

| 命令 | 作用 |
|---|---|
| `agent-guild init --workspace .guild [--with-planner]` | 初始化工作区、内置角色与有上限记忆文件 |
| `agent-guild roles list \| add <name>` | 查看或脚手架生成新的自定义角色 |
| `agent-guild dispatch --title ... --request ... --run` | 派发并执行一张工单 |
| `agent-guild gaps list \| create \| resolve \| gate` | 管理永久编号缺口台账与零 P0/P1 门禁（退出码 0/2/3） |
| `agent-guild gate check-command \| check-report` | 运行操作红线、密钥防泄露与发布前门禁检查 |
| `agent-guild dream --workspace .guild` | 执行夜间复盘与记忆整理 |
| `agent-guild serve --workspace .guild --port 8780` | 启动仅监听本机的 REST API 与 Web 看板 |
| `agent-guild github-poll --repo owner/repo --bot-login ...` | 轮询 GitHub 评论并防机器人互相回复死循环 |
| `agent-guild doctor --workspace .guild` | 一键体检：角色、异家配置、记忆上限、缺口门禁、7 天评分 |

## 安全边界说明

请务必分清**护栏**与**内核级隔离**：
- `scout` 等只读角色通过命令规则检查、`PATH` 拦截桩和 `git pre-push` 钩子防止误写误推，但它们仍运行在当前系统用户下；只要进程能直接调用绝对路径二进制，就不是内核级安全沙箱。
- 需要严格安全隔离时，请为不同角色分配独立的 Linux 系统用户、只读挂载目录或容器运行。
- `serve` 默认只绑定 `127.0.0.1`，不建议直接暴露到公网。

## 实测范围与未测边界

- **已在本机实测**：全套单元测试与端到端测试（`unittest` 覆盖缺口台账原子写/防软链/门禁、五维评审与四类停机条件、红线与只读沙箱、记忆上限与夜间复盘、Shell/OpenAI/Anthropic 模拟 HTTP 后端、4-Agent 端到端返工闭环、HTTP API/Bearer 鉴权/HMAC Webhook/看板、完整 CLI）；`keepalive.sh` 与 `safe_reload.sh` 语法检查。
- **未连真实外部服务实测**：未在本次发布前用真实付费 API Key 驱动外部 Claude/Codex/Gemini CLI 或真实 GitHub 仓库轮询；首次接入真实后端前，建议先在测试仓库演练一次“故意引入缺陷 → 返工 → 停机”闭环。

## 许可

本项目采用 [MIT License](LICENSE) 开源。
