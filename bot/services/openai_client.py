from functools import lru_cache

from openai import AsyncOpenAI

from bot.config import get_settings


@lru_cache(maxsize=1)
def get_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=get_settings().openai_api_key)
