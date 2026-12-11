# Mini AI Gateway

一个基于 **FastAPI + AsyncOpenAI + httpx** 从零渐进搭建的轻量级 AI 网关实战项目，聚焦 **AI Infra 工程能力**（异步流式传输、连接池复用、超时与指数退避重试、降级路由、限流、可观测性与压测）。

---

## 当前已实现特性（v0.2.0）

- **异步 SSE 流式代理**（Day 1）：基于 `StreamingResponse` 与 `AsyncGenerator` 透传大模型流式输出，使用单调时钟 `time.perf_counter()` 精确统计 **TTFT（首字延迟）** 与总耗时。
- **连接池复用与精细超时**（Day 2）：通过 `lifespan` 管理全局 `httpx.AsyncClient` 与 `AsyncOpenAI`，显式配置 `Limits` 与四段 `Timeout`（`connect` / `read` / `write` / `pool`）。
- **可控重试与优雅降级**（Day 2）：关闭 SDK 内置重试（`max_retries=0`）避免重试风暴；在发送 SSE 响应头之前完成建连与**指数退避 + 随机抖动（Jitter）**重试，超时/故障返回标准 `504` / `502` 而非 500 崩溃。
- **客户端断连资源释放**（Day 2）：捕获 `asyncio.CancelledError` 并在 `finally` 中调用 `await stream.close()`，及时释放上游连接与推理算力。

---

## 目录结构

```text
mini-ai-gateway/
├── main.py                    # 当前最新版本网关入口（v0.2.0）
├── lesson-01-streaming/       # Day 1 阶段快照：基础流式代理与 TTFT 统计
├── lesson-02-timeout-retry/   # Day 2 阶段快照：连接池、超时重试与断连清理
├── docs/
│   ├── week1-roadmap.md       # 第一周（7 天）任务路线与实测打卡
│   ├── day1-qa-notes.md       # Day 1 自检 Q&A 与严格批注
│   ├── day2-qa-notes.md       # Day 2 自检 Q&A 与严格批注
│   └── knowledge-gaps.md      # 实战暴露的知识盲区与纠偏手册
├── .env.example               # 环境变量模板
├── requirements.txt           # 核心依赖
└── requirements-frozen.txt    # 锁定版本依赖（迁移环境用）
```

---

## 快速开始

### 1. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 配置环境变量

复制 `.env.example` 为 `.env`，填入你的 OpenAI 兼容模型配置：

```env
LLM_BASE_URL=https://your-provider-base-url/v1
LLM_API_KEY=your-api-key
LLM_MODEL=your-model-name
```

### 3. 启动服务

```powershell
uvicorn main:app --reload --host 127.0.0.1 --port 18000
```

---

## 接口验证（Windows PowerShell）

### 1. 正常流式请求（观察 TTFT 与流式输出）

```powershell
curl.exe -N -X POST http://127.0.0.1:18000/v1/chat/stream `
  -H "Content-Type: application/json" `
  -d '{\"prompt\": \"用三句话解释什么是并发和并行\"}'
```

> 吐字中途按 `Ctrl+C` 可验证服务端 `CancelledError` 捕获与上游流连接释放。

### 2. 短超时重试与 504 降级验证

```powershell
curl.exe -i -N -X POST http://127.0.0.1:18000/v1/chat/stream `
  -H "Content-Type: application/json" `
  -d '{\"prompt\": \"写一篇500字关于操作系统的短文\", \"timeout\": 0.1}'
```

---

## 阶段实测数据

### 冷连接 vs 热连接复用（Day 1）

| 指标 | 第 1 次请求（冷连接/冷启动） | 第 2 次请求（热连接复用） | 对比 |
| :--- | :---: | :---: | :---: |
| **TTFT（首字延迟）** | `5444.5 ms` | **`876.6 ms`** | 降低 **6.2 倍** |
| **Decode 耗时** | `450.5 ms`（75 chunks） | `395.6 ms`（80 chunks） | 稳定 ~5–6 ms/chunk |
| **总耗时** | `5895.0 ms` | **`1272.2 ms`** | — |

### 超时重试与断连释放（Day 2）
- `timeout=0.1` 触发 3 次尝试（指数退避 + 抖动：`2.06s -> 4.09s`），精准返回 `504 Gateway Timeout`。
- 流式吐出 296 个 chunks 后客户端 `Ctrl+C` 断开，服务端立刻捕获 `CancelledError` 并关闭上游流连接。

---

## 学习与复盘文档

- 路线图与进度：[docs/week1-roadmap.md](docs/week1-roadmap.md)
- 知识盲区手册：[docs/knowledge-gaps.md](docs/knowledge-gaps.md)
- 每日严格复盘：[Day 1](docs/day1-qa-notes.md) | [Day 2](docs/day2-qa-notes.md)
