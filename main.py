import json
import os
import random
import time
from typing import AsyncGenerator

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from openai import (
    AsyncOpenAI,
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
    APIError
)
from contextlib import asynccontextmanager
from pydantic import BaseModel, Field
from fastapi.responses import StreamingResponse
import asyncio
from httpx import AsyncClient, Limits, Timeout

load_dotenv()


MAX_HTTP_CONNECTIONS = 100
MAX_HTTP_KEEPALIVE_CONNECTIONS = 30
MAX_HTTP_KEEPALIVE_EXPIRED_TIMEOUT = 30
MAX_RETRIES = 2  # 额外重试次数，即3次
DEFAULT_TIMEOUT = 30.0
BASE_RETRY_DELAY = 2

RETRYABLE_ERRORS =(
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
)

# 用lifespan 管理客户端生命周期
client: AsyncOpenAI | None = None
http_client: AsyncClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client, http_client
    http_client = AsyncClient(
            timeout=Timeout(
                connect=5.0,
                read=30.0,
                write=10.0,
                pool=5.0
            ),
            limits=Limits(
                max_connections=MAX_HTTP_CONNECTIONS,
                max_keepalive_connections=MAX_HTTP_KEEPALIVE_CONNECTIONS,
                keepalive_expiry=MAX_HTTP_KEEPALIVE_EXPIRED_TIMEOUT
            )
        )
    client = AsyncOpenAI(
        api_key=os.getenv("LLM_API_KEY"),
        base_url=os.getenv("LLM_BASE_URL"),
        max_retries=0,
        http_client=http_client
    )
    yield
    await client.close()
    await http_client.aclose()


app = FastAPI(title="Mini AI Gateway", version="0.2.0", lifespan=lifespan)


class ChatRequest(BaseModel):
    prompt: str
    timeout: float | None = Field(default=None, gt=0, description="单词上游调用超时时间（秒）， 用于调试/覆盖默认时间。")

async def create_stream_with_retry(prompt, timeout):
    """发送SSE响应头之前，完成与上游服务的建连与重试"""
    if client is None:
        raise RuntimeError("LLM client has not been initialized")

    model =  os.getenv("LLM_MODEL", "deepseek-flash")
    last_err: Exception | None = None

    for i in range(0, MAX_RETRIES + 1):
        try:
            stream = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "user", "content": prompt}
                ],
                stream=True,
                timeout=timeout
            )
            return stream
        except RETRYABLE_ERRORS as e:
            last_err = e
            delay = BASE_RETRY_DELAY * (2 ** i) + random.uniform(0, 0.2)
            if i >= MAX_RETRIES:
                print(f"[Retry]正在尝试第{i + 1}/ {MAX_RETRIES + 1}次失败...，次数耗尽。{e.message}")
                break
            if isinstance(last_err, APITimeoutError):
                print(f"[Retry]API超时，正在尝试第{i + 1}/ {MAX_RETRIES + 1}次失败...，{delay:.2f} s后开始重试。")
            elif isinstance(last_err, APIConnectionError):
                print(f"[Retry]API连接超时，正在尝试第{i + 1}/ {MAX_RETRIES + 1}次失败...，{delay:.2f} s后开始重试。")
            elif isinstance(last_err, RateLimitError):
                print(f"[Retry]429速率限制，正在尝试第{i + 1}/ {MAX_RETRIES + 1}次失败...，{delay:.2f} s后开始重试。")
            else:
                print(f"[Retry]5xx服务端错误，正在尝试第{i + 1}/ {MAX_RETRIES + 1}次失败...，{delay:.2f} s后开始重试。")
            await asyncio.sleep(delay)
        except APIError as e:
            print(f"[Error] 上游返回不可重试错误：status={getattr(e, 'status_code', None)}, message={e.message}")
            raise HTTPException(
                status_code=getattr(e, "status_code", None) or 502,
                detail=f"Upstream API error: {e.message}"
            )
        except Exception as e:
            print(f"[Error] 创建流中途异常（不可重试）: {type(e).__name__}: {e}")
            raise
    if isinstance(last_err, APITimeoutError):
        raise HTTPException(
            status_code=504,
            detail=f"Upstream LLM timeout after: {MAX_RETRIES + 1} attempts (timeout={timeout}s)"
        ) from last_err

    raise HTTPException(status_code=502, detail=f"Upstream LLM unavailable after {MAX_RETRIES + 1} attempts: {type(last_err).__name__}")


async def llm_stream_generator(stream, t_start) -> AsyncGenerator[str, None]:
    t_first: float | None = None
    chunk_count = 0
    try:
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if not delta:
                continue

            if t_first is None:
                t_first = time.perf_counter()
                ttft_ms = (t_first - t_start) * 1000
                print(f"[Metric] TTFT: {ttft_ms:.1f} ms")

            chunk_count += 1

            # sse数据格式：data：开头， 以\n\n结尾
            yield f"data: {delta}\n\n"

        total_ms = (time.perf_counter() - t_start) * 1000
        print(f"[Metric] Done | Chunks: {chunk_count} | Total_ms: {total_ms:.1f} ms")
        yield "data: [DONE]\n\n"
    except asyncio.CancelledError:
        elapsed_ms = (time.perf_counter() - t_start) * 1000
        print(f"客户端断开，准备释放资源...| Chunks: {chunk_count} | Elapsed_ms: {elapsed_ms:.1f} ms ")
        raise
    except Exception as e:
        print(f"[Error] 流式传输中途异常（不可重试）: {type(e).__name__}: {e}")
        err_payload = json.dumps({"error": type(e).__name__, "message": str(e)}, ensure_ascii=False)
        yield f"event: error\ndata: {err_payload}\n\n"
    finally:
        await stream.close()
        print("[Cleanup] 已关闭上游流连接")


@app.post("/v1/chat/stream")
async def chat_stream(req: ChatRequest):
    t_start = time.perf_counter()
    prompt = req.prompt
    timeout = req.timeout if req.timeout else DEFAULT_TIMEOUT
    stream = await create_stream_with_retry(prompt, timeout)
    return StreamingResponse(
        content=llm_stream_generator(stream, t_start),
        media_type="text/event-stream"
    )
