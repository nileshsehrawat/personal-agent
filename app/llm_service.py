import logging
import time

from groq import Groq, RateLimitError

from app.config import GROQ_API_KEY, LLM_FALLBACK_MODELS, LLM_MODEL

logger = logging.getLogger(__name__)

client = Groq(api_key=GROQ_API_KEY)

# Longest wait for a limit to clear. The per-minute limit clears in seconds, the daily one does not.
MAX_WAIT_SECONDS = 45


def _retry_after(error: RateLimitError) -> float:
    try:
        return float(error.response.headers.get("retry-after", ""))
    except ValueError:
        return float("inf")


def complete(**kwargs):
    """
    Chat completion that survives Groq's free-tier limits. Each model has its own per-minute
    and daily quota, so a limited model hands over to the next one. If all are limited, waits
    up to twice for the first to clear, then raises RateLimitError.
    """
    models = [LLM_MODEL, *LLM_FALLBACK_MODELS]
    limited = client.with_options(max_retries=0)
    for attempt in range(3):
        waits = {}
        for model in models:
            try:
                return limited.chat.completions.create(model=model, **kwargs)
            except RateLimitError as e:
                waits[model], last = _retry_after(e), e
                logger.warning(f"{model} is rate limited, retry after {waits[model]}s")
        wait = min(waits.values())
        if attempt == 2 or wait > MAX_WAIT_SECONDS:
            raise last
        time.sleep(wait + 0.5)


def ask_llm(message: str) -> str:
    try:
        return complete(messages=[{"role": "user", "content": message}]).choices[0].message.content
    except Exception as e:
        logger.exception("Groq request failed")
        return f"Error: {str(e)}"
