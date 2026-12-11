# Day 1 驾驭者（Harness）自检 Q&A 笔记

> **批注原则**：实事求是，对就对、错就错、猜的就是没掌握，不和稀泥。每题明确给出判定结果（`✅ 正确` / `⚠️ 不完整` / `❌ 错误`）、错因剖析和标准结论。

---

## Q1：为什么代码里用 `time.perf_counter()` 而不是 `time.time()`？

### 我的回答
> 因为高精度时钟更加准确，大模型通常以 ms 作为计量单位，`time()` 是以 s 为单位的。

### 批注：`❌ 错误`
- **错在哪**：
  1. **基础事实错误**：`time.time()` 和 `time.perf_counter()` 的返回值单位**都是秒（`float`）**，不存在“`time()` 是秒、`perf_counter()` 是毫秒”的区别。这里明显是在靠猜，说明对这两个 API 的返回值定义还不清楚。
  2. **遗漏核心原因**：只提了精度，完全漏掉了工程上禁用 `time.time()` 算耗时的**首要原因——时钟回拨（非单调性）**。
- **标准结论**：
  1. **首要原因（单调性）**：`time.time()` 取的是系统墙上时钟（Wall Clock，`monotonic=False`）。服务器通过 NTP 同步时间或人为修改时间时，时钟可能**往回跳**，导致 `t_end - t_start` 算出**负数**，污染监控指标。`time.perf_counter()` 是单调时钟（`monotonic=True`），只增不减，不受系统校时影响。
  2. **次要原因（精度）**：两者单位都是秒，但 `time.time()` 受限于 64 位 `float` 有效位数（整数已占 10 位，小数最多保留约 6~7 位），且在 Windows 下底层调用 `GetSystemTimeAsFileTime()`，最小跳变步长高达 `15.625 ms`；而 `perf_counter()` 调用 `QueryPerformanceCounter()`，分辨率达 `0.1 μs`。
  3. **口诀**：记“绝对时间点”用 `time.time()`（纳秒用 `time.time_ns()`）；算“耗时/间隔”一律用 `time.perf_counter()`。

### 本机实测验证（Windows）
```python
>>> time.get_clock_info("time")
namespace(implementation='GetSystemTimeAsFileTime()', monotonic=False, adjustable=True, resolution=0.015625)

>>> time.get_clock_info("perf_counter")
namespace(implementation='QueryPerformanceCounter()', monotonic=True, adjustable=False, resolution=1e-07)
```
- 本机 `time.time()` 步长 `15.625 ms`，比单个 chunk 耗时（`5~6 ms`）还粗，无法用于细粒度耗时统计；`perf_counter()` 分辨率 `1e-7 s`（`0.0001 ms`）且单调递增。

---

## Q2：如果用户在模型吐到一半时直接关掉了浏览器/终端，`llm_stream_generator` 会发生什么？

### 我的回答
> `llm_stream_generator` 会继续流式输出，因为客户端的关闭，服务器或者网关并无感知，可以检测减少不必要的输出。至于 `GeneratorExit` / 上游连接释放，就不太清楚了。

### 批注：`❌ 错误`
- **错在哪**：
  1. **前提判断错误**：“客户端关闭后服务器/网关无感知、生成器会继续流式输出”是错的。TCP 断开后，FastAPI / Starlette 的 `StreamingResponse` **能够感知断连**，并会主动关闭异步生成器（在暂停的 `yield` 处抛入 `GeneratorExit` / `asyncio.CancelledError`），生成器不会一直跑下去。
  2. **没有打中真正的问题点**：真正的风险不是“网关不知道客户端断了”，而是**“网关知道客户端断了、生成器退出了，但如果没写清理逻辑，上游 LLM 的 HTTP 流连接可能没立刻关掉”**。
- **标准结论**：
  1. 客户端断开 → ASGI 服务器（Uvicorn）收到 `http.disconnect` → `StreamingResponse` 终止生成器并抛出 `GeneratorExit` / `asyncio.CancelledError`。
  2. 若未在 `finally` 中显式关闭上游流（`await stream.close()`），上游连接可能滞留到 GC 回收才关闭，期间持续占用连接池；对于自建推理引擎（如 vLLM），GPU 还会继续把剩余 token 算完，白白浪费显存（KV Cache）和算力。
  3. **标准写法**：
     ```python
     async def llm_stream_generator(prompt: str) -> AsyncGenerator[str, None]:
         stream = await client.chat.completions.create(
             model=os.getenv("LLM_MODEL", "deepseek-chat"),
             messages=[{"role": "user", "content": prompt}],
             stream=True,
         )
         try:
             async for chunk in stream:
                 delta = chunk.choices[0].delta.content if chunk.choices else None
                 if delta:
                     yield f"data: {delta}\n\n"
         except asyncio.CancelledError:
             print("[Metric] 客户端已断开，中止生成")
             raise
         finally:
             # 无论正常结束还是异常中断，立刻关闭上游连接
             await stream.close()
     ```

---

## Q3：为什么流式输出时，前端体验主要看 TTFT，而不是 Total Time？

### 我的回答
> 因为首 token 的时间代表着用户在输入完问题后所需要的等待时间，或者说是前端界面有变化需要的等待时间，是用户判断对话状态是否正常进行的一个标准。如果等待时间过长，用户不清楚到底发生了什么，会陷入焦虑。但是如果首 token 时间很快，紧接着就是流式的内容，后续前端的状态也会一直跟着变化，所以总时间长会被这些稀释掉。

### 批注：`✅ 正确`
- **评价**：交互体验与用户心理层面逻辑准确，结论到位。
- **AI Infra 视角补充**（进阶必知）：
  1. 体验成立的前提是：后续吐字速度（**TPOT**，Time Per Output Token）要快于人类阅读速度（约 5~10 tokens/s），否则用户依然会觉得卡顿。
  2. 底层硬件瓶颈不同：
     - **TTFT** 对应 **Prefill（预填充）阶段**，瓶颈主要是 **GPU 算力（Compute-bound）**。
     - **TPOT** 对应 **Decode（解码）阶段**，瓶颈主要是 **显存带宽（Memory-bandwidth-bound）**。

---

## 附：Day 1 冷/热连接 TTFT 对比实测

| 指标 | 第 1 次请求（冷连接/冷启动） | 第 2 次请求（热连接复用） | 变化 |
| :--- | :--- | :--- | :--- |
| **TTFT（首字延迟）** | `5444.5 ms` | **`876.6 ms`** | **快 6.2 倍（直降 4.5 秒）** |
| **Decode 阶段耗时** | `450.5 ms`（75 chunks） | `395.6 ms`（80 chunks） | 稳定在 **5~6 ms / chunk** |
| **总耗时** | `5895.0 ms` | **`1272.2 ms`** | 显著改善 |

**结论**：验证了 `lifespan` 全局复用 `AsyncOpenAI` 客户端连接池的必要性，以及压测前必须 **Warm-up（预热）** 的工程常识。
