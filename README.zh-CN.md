# JVMind 社区版

<p align="center">
  <a href="./LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg"></a>
  <a href="https://pypi.org/project/jvmind-ce/"><img alt="PyPI" src="https://img.shields.io/pypi/v/jvmind-ce.svg"></a>
  <a href="https://pypi.org/project/jvmind-ce/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/jvmind-ce.svg"></a>
  <a href="https://gitee.com/jvmind-ce/jvmind-ce"><img alt="Gitee" src="https://img.shields.io/badge/Gitee-jvmind--ce-c71d23"></a>
</p>

> 一个由 AI 驱动的 JVM 诊断智能体。**单用户 · 本地优先 · 开源。**
>
> An AI-powered JVM diagnostics agent. **Single-user · local-first · open source.**
>
> [English Documentation](./README.md) · [Gitee 镜像](https://gitee.com/jvmind-ce/jvmind-ce) · [报告 Bug](https://github.com/jvmind/jvmind-ce/issues/new?template=bug.md) · [功能建议](https://github.com/jvmind/jvmind-ce/issues/new?template=feature.md)

JVMind CE 是基于 OpenAI 兼容大模型的 JVM 性能诊断助手，以本地 Web 服务形式运行，支持上传日志/转储，并通过 SSE 流式返回诊断结论。

> **信创 / 私有化友好** — 支持 Ollama 完全离线推理：GC 日志、线程与堆转储、对话内容均不离开本机，适合金融、政务等对数据敏感的场景。

- 🧠 **LangGraph Agent** — 通过 LangGraph 状态机编排工具（原生 OpenAI function-calling）
- 🪵 **GC 日志分析** — 支持 JDK 8 / 11 / 17 / 21 / 25 各代收集器（G1、Parallel、ZGC、Shenandoah、Serial、CMS），纯正则解析，零外部运行时依赖
- 🧵 **jstack 线程栈分析** — 死锁检测、锁竞争热点、线程池分布、火焰图、单线程钻取
- 💾 **Heapdump 分析（可选）** — 通过 Eclipse MAT 解析 GB 级 hprof 文件（需 JDK 21），自带 query-service 插件
- 🧩 **集成 API（APM / CI）** — 无头 `POST /api/integrations/analyze`：传预签名 GC/jstack/heapdump URL，拿回结构化 JSON。附 SkyWalking webhook 桥接
- 🔌 **OpenAI 兼容 LLM** — DeepSeek、OpenAI、通义千问、Kimi、Ollama（本地）等，热重载 UI 配置
- 🏠 **Ollama 本地推理** — 完全离线运行，数据不离开本机，免 API Key，零成本

社区版**不含**计费、团队管理、配额限制等能力。如需这些功能请使用商业版。

![JVMind CE 界面截图](frontend/public/image/chat_window.png)

> **在线看示例报告：** [GC 日志（CMS 晋升失败）](https://jvmind.github.io/jvmind-ce/report.html?demo=gc) · [jstack 线程栈](https://jvmind.github.io/jvmind-ce/report.html?demo=jstack) — 真实日志、只读、无需 LLM Key。自托管：`/report.html?demo=gc`。

---

## 快速开始

### 从 PyPI 安装

```bash
pip install jvmind-ce
jvmind
# 浏览器打开 http://127.0.0.1:8000
```

### 从源码安装（开发者模式）

```bash
git clone https://github.com/jvmind/jvmind-ce.git
cd jvmind-ce
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
jvmind
```

### 配置 LLM

首次启动界面会引导填写 API Key。两种选择：

**方式 A — 远程 LLM 提供商（DeepSeek、OpenAI 等）：**

```bash
cp .env.example .env
# 编辑 .env：
OPENAI_API_KEY=sk-xxxxxxxxxxxxxxxx
OPENAI_BASE_URL=https://api.deepseek.com/v1
OPENAI_MODEL=deepseek-chat
```

**方式 B — 本地 Ollama（无需 API Key，零成本，完全离线）：**

```bash
# 1. 安装并启动 Ollama：https://ollama.com
# 2. 拉取模型：
ollama pull qwen2.5
# 3. 在 JVMind 界面设置（⚙️）中点击「Ollama · 本地」预设
#    或通过 .env 配置：
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_MODEL=qwen2.5
#    留空 OPENAI_API_KEY——Ollama 不需要。
```

Agent 使用原生 OpenAI function-calling，任何支持 `tools` 参数的模型都可以。远程推理推荐 `deepseek-chat`，本地 Ollama 推荐 `qwen2.5` 或 `llama3.1`。

> **隐私说明**：使用 Ollama 本地模型时，所有数据（GC 日志、线程转储、堆转储、对话内容）都不会离开你的机器。

### 远程 / 托管型 OpenAI 兼容服务商

以下为社区列出，未经 JVMind 团队审核或背书：

**DemonRoute**（[demonroute.com](https://demonroute.com/)）—— 通过通用 OpenAI 兼容路径接入的开放权重模型托管网关：

```bash
OPENAI_BASE_URL=https://api.demonroute.com/v1
OPENAI_API_KEY=<你的 DemonRoute 密钥>
OPENAI_MODEL=<https://demonroute.com/models 中的任意 slug>
```

先说明两点：它采用预付费（加密货币或银行卡，余额为 $0 即硬性停止）；DemonRoute 自称不记录 IP 日志、不保留提示词——这是对方的说法，并非 JVMind 的结论。GC 日志与线程转储可能包含主机名和客户数据，选用任何托管服务商前请自行权衡。Agent 依赖原生 tool calling，推荐某个模型前请先用工具链路径实测。

---

## 功能

### GC 日志分析

打开 **📊 GC 日志** 标签页，上传日志文件。流程：

1. 流式上传 → 存原始文本到 DB
2. 解析器（纯正则）抽取事件，计算统计，生成概览
3. 渲染：8 张状态卡 + 收集器分项表 + 堆变化曲线 + 停顿分布柱状图 + Top10 慢事件
4. 触发流式 LLM 诊断（按结构化模板：整体健康度 / 关键问题 / 参数调优 / 后续观察）

支持的收集器：**G1** · **Parallel** · **Serial** · **ZGC** · **Shenandoah** · **CMS**。JDK 9+ 统一日志与 JDK 8 PrintGCDetails 都支持。

### jstack 线程栈分析

打开 **🧵 线程栈** 标签页，上传 `jstack -l` 转储。功能：

- 线程状态直方图（RUNNABLE / BLOCKED / WAITING / TIMED_WAITING）
- 死锁检测与锁链可视化
- 锁竞争热点（持有者 + 等待者列表，点击钻取）
- 线程池分布、火焰图、单线程钻取
- 流式 LLM 诊断（整体 + 单线程）

### Heapdump 分析（可选，需 Eclipse MAT + JDK 21）

**🔍 堆转储** 标签页支持上传 GB 级 `.hprof`。架构：

```
  浏览器 ─▶ FastAPI（上传路由） ─▶ 本地盘: <dump_dir>/<report_id>/
                                              │
                                              ▼
                            worker_loop ─▶ ParseHeapDump.sh
                                              │
                                              ▼
                          ┌───── query-service（HTTP） ◀─────┐
                          │   自带于 vendor/mat/             │
                          └──────────────────────────────────┘
                                              │
                                              ▼
  浏览器 ◀────── SSE 进度 / JSON 查询结果 ◀───── FastAPI 代理
```

**一键安装 MAT 和 query-service：**

```bash
./scripts/install_mat.sh /opt/mat
# 或：MAT_HOME=/opt/mat ./scripts/install_mat.sh
```

脚本会下载 Eclipse MAT、解压，并把自带的 `com.jvmind.mat.query-0.1.0.jar` 复制到 MAT 的 plugins 目录。**注意：MAT 依赖 JDK 21。** 然后配置并启动：

```bash
# .env
MAT_HOME=/opt/mat
MAT_QUERY_SERVICE_URL=http://127.0.0.1:8090
```

```bash
# 终端 1：query-service
/opt/mat/MemoryAnalyzer -consoleLog -nosplash \
    -application com.jvmind.mat.query.QueryServiceApp

# 终端 2：heapdump worker（独立进程）
jvmind-worker
```

query-service jar 已包含在 `vendor/mat/`，用户无需自己编译 Java。

### 集成 API（APM / CI）

面向外部工具的无头接口——无需浏览器、无需会话：

```bash
curl -s http://127.0.0.1:8000/api/integrations/analyze \
  -H 'Content-Type: application/json' \
  -d '{"type":"heapdump","url":"https://oss.example.com/app.hprof?Expires=..."}'
```

- `gc` / `jstack` → 同步返回结构化统计。
- `heapdump` → 流式下载到本地盘、建 `QUEUED` 任务、返回 `{report_id, poll_url}`。
- 预签名 URL 让 GB 级 dump 不进请求体；默认拦截内网/回环目标（SSRF 安全）。

完整契约见 [`docs/INTEGRATION_API.md`](docs/INTEGRATION_API.md)，开箱即用的
SkyWalking/APM webhook 桥接见 [`scripts/skywalking_bridge.py`](scripts/skywalking_bridge.py)。

### Agent 内部结构

Agent 是 `react_agent/graph/` 中的 **LangGraph** 状态机：

- `facade.LangGraphAgent` — agent 的公开 API
- `graph_builder.build_graph` — 节点编排（Agent → Tools → Finalize）
- `nodes` — 工具执行 + 结构化推理（OOM 跨域诊断）
- `sse_adapter` — 产生 `user` / `token` / `step` / `fact_added` / `final` / `error` / `done` 事件
- `llm_compat` — summarizer 与 skills 路由共用的非流式 chat 助手

默认走原生 OpenAI function-calling。若 provider 拒绝 `tools` 参数，agent 会清晰报错而不是悄悄降级。

---

## 配置

完整配置见 [`.env.example`](./.env.example)。关键变量：

| 变量 | 默认 | 用途 |
|------|------|------|
| `HOST` / `PORT` | `127.0.0.1` / `8000` | 监听地址 |
| `DATABASE_URL` | `sqlite:///./data/app.db` | SQLAlchemy 连接串，生产可切 PostgreSQL |
| `OPENAI_API_KEY` | — | 远程提供商必填；使用本地 Ollama 时留空 |
| `OPENAI_BASE_URL` | `https://api.deepseek.com/v1` | 任何 OpenAI 兼容端点 |
| `OPENAI_MODEL` | `deepseek-chat` | 模型名 |
| `OPENAI_TIMEOUT_SECONDS` | `60` | 单次 LLM 调用超时 |
| `CONFIG_ENCRYPTION_KEY` | — | 落盘 API Key 加密主密钥 |
| `HEAPDUMP_*` | 见 `.env.example` | 仅 heapdump 分析功能相关 |

界面也有 ⚙️ 配置弹窗用于 LLM 配置，修改后热重载 agent 并重新加密存储的 Key。

---

## 开发

```bash
# 开发服务器（自动重载）
uvicorn server:app --reload --port 8000

# 运行所有测试
python -m pytest _tests --no-cov

# 前端开发（Vite hot-reload）
cd frontend && npm install && npm run dev

# 前端生产构建
cd frontend && npm run build

# Heapdump worker（独立进程）
jvmind-worker
```

项目结构：

```
jvmind-ce/
├── server.py              # FastAPI 入口
├── app/                   # 路由、中间件、helpers
├── react_agent/
│   ├── graph/             # LangGraph agent（默认）
│   ├── gc_analyzer/       # GC 日志解析（多 JDK 适配）
│   ├── jstack_analyzer.py
│   ├── mat_tools.py       # Heapdump 工具封装
│   ├── heapdump_worker/   # MAT 后台解析
│   ├── memory_db.py
│   ├── user_manager_db.py # 单用户版
│   └── db.py / models.py
├── frontend/              # vanilla JS + Vite
├── vendor/mat/            # 自带 query-service jar
├── scripts/install_mat.sh # 一键安装 MAT
└── _tests/                # pytest 套件（146 个测试）
```

## 许可证

MIT — 见 [LICENSE](./LICENSE)。

## 贡献

参见 [CONTRIBUTING.md](./CONTRIBUTING.md) 与 [CONVENTIONS.md](./CONVENTIONS.md)。

## 致谢

JVMind CE 是从商业版 JVMind 中抽取而来。商业版包含多用户认证、团队协作、Paddle 计费、PostHog 分析等能力，本仓库刻意省略。