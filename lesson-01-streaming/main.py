# Day 1：搭建项目骨架，实现 FastAPI 流式接口 + TTFT / 总耗时统计
import os
import time
from typing import AsyncGenerator

from dotenv import load_dotenv
from fastapi import FastAPI
from openai import AsyncOpenAI
from contextlib import asynccontextmanager
from pydantic import BaseModel
from fastapi.responses import StreamingResponse

load_dotenv()


# 用lifespan 管理客户端生命周期
client: AsyncOpenAI | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client
    client = AsyncOpenAI(
        api_key=os.getenv("LLM_API_KEY"),
        base_url=os.getenv("LLM_BASE_URL"),
        timeout=30.0
    )
    yield
    await client.close()


app = FastAPI(title="Mini AI Gateway", version="0.1.0", lifespan=lifespan)


class ChatRequest(BaseModel):
    prompt: str


async def llm_stream_generator(req: ChatRequest) -> AsyncGenerator[str, None]:
    if client is None:
        raise RuntimeError("LLM client has not been initialized")
    prompt = req.prompt
    t_start = time.perf_counter()
    t_first: float | None = None
    
    chunk_count = 0
    
    stream = await client.chat.completions.create(
        messages=[
            {"role": "user", "content": prompt}
        ],
        model=os.getenv("LLM_MODEL", "deepseek-flash"),
        stream=True
    )
    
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

    
    

@app.post("/v1/chat/stream")
async def chat_stream(req: ChatRequest):
    return StreamingResponse(
        content=llm_stream_generator(req),
        media_type="text/event-stream"
    )
