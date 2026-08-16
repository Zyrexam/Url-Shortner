from fastapi import FastAPI, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from contextlib import asynccontextmanager
from db import get_db, init_db
from models import Short, URLRequest
from snowflake import SnowflakeGenerator
from utils import encode_base62
from fastapi.responses import RedirectResponse, JSONResponse
from redis_client import redis_client
import asyncio
import uuid
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from fastapi.middleware.cors import CORSMiddleware
from slowapi.middleware import SlowAPIMiddleware
from config import settings

limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/0",
    strategy="fixed-window",
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    print("init DB")
    yield

app = FastAPI(lifespan=lifespan)

app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)
snowflake_gen = SnowflakeGenerator(1)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # allow all origins
    allow_credentials=False,
    allow_methods=["*"],  # allow all HTTP methods
    allow_headers=["*"],  # allow all headers
)

app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.get("/{code}")
@limiter.limit("5/second")
async def get_url(request: Request, code: str, db: AsyncSession = Depends(get_db)):

    lock_key = f"lock:{code}"
    cached_url = await redis_client.get(code)
    if cached_url:
        return RedirectResponse(url=cached_url, status_code=302)

    lock_value = str(uuid.uuid4())
    lock_acquired = await redis_client.set(lock_key, lock_value, nx=True, ex=5)

    if lock_acquired:
        try:
            cached_url = await redis_client.get(code)
            if cached_url:
                return RedirectResponse(url=cached_url, status_code=302)

            result = await db.execute(
                select(Short).where(Short.code == code)
            )
            short = result.scalar_one_or_none()

            if not short:
                return JSONResponse(status_code=404, content={"error": "Not found"})

            await redis_client.set(code, short.url, ex=3600)

            return RedirectResponse(url=short.url, status_code=302)

        finally:
            current_val = await redis_client.get(lock_key)
            if current_val == lock_value:
                await redis_client.delete(lock_key)

    else:
        for _ in range(10):  # retries
            await asyncio.sleep(0.2)  # non-blocking

            cached_url = await redis_client.get(code)
            if cached_url:
                return RedirectResponse(url=cached_url, status_code=302)

        # Fallback
        result = await db.execute(
            select(Short).where(Short.code == code)
        )
        short = result.scalar_one_or_none()

        if not short:
            return JSONResponse(status_code=404, content={"error": "Not found"})

        return RedirectResponse(url=short.url, status_code=302)


@app.post("/shorten")
@limiter.limit("1/second")
async def create_short(request: Request, url_req: URLRequest, db: AsyncSession = Depends(get_db)):

    # Check if URL already exists
    result = await db.execute(
        select(Short).where(Short.url == str(url_req.url))
    )
    existing = result.scalar_one_or_none()

    if existing:
        await redis_client.set(existing.code, existing.url, ex=3600)

        return {
            "message": "URL already shortened",
            "code": existing.code,
            "url": existing.url
        }

    # Generate Snowflake ID (non-blocking)
    unique_id = await asyncio.to_thread(next, snowflake_gen)

    # Convert to Base62
    code = encode_base62(unique_id)

    # Insert into DB
    new_short = Short(code=code, url=str(url_req.url))
    db.add(new_short)
    await db.commit()

    await redis_client.set(code, str(url_req.url), ex=3600)

    return {
        "message": "Short URL created",
        "code": code,
        "url": str(url_req.url)
    }
