import logging
import time
from typing import List, Optional

from groq import APIConnectionError, APIStatusError, Groq, InternalServerError, RateLimitError

from app.config import GROQ_API_KEY, LLM_FALLBACK_MODELS, LLM_MODEL

logger = logging.getLogger(__name__)

client = Groq(api_key=GROQ_API_KEY, timeout=40, max_retries=0)

# Longest wait for a limit to clear. The per-minute limit clears in seconds, the daily one does not.
MAX_WAIT_SECONDS = 45
# The last model is the weakest, so wait this long for a better one before using it
SHORT_WAIT_SECONDS = 5
OUTAGE_WAIT_SECONDS = 3
UNUSABLE = (404, 413)  # a retired model, or a request over that model's size limit: another one may still work
TEMPORARY = (RateLimitError, APIConnectionError, InternalServerError)


def _retry_after(error: Exception) -> float:
    if not isinstance(error, RateLimitError):
        return OUTAGE_WAIT_SECONDS
    try:
        return float(error.response.headers.get("retry-after", ""))
    except ValueError:
        return float("inf")


def complete(models: Optional[List[str]] = None, **kwargs):
    """
    Chat completion that survives rate limits and outages. Each model has its own quota, so a
    failing model hands over to the next one. If all fail, waits up to twice for the first to
    recover, then raises the last error. Pass models to use another list.
    """
    models = models or [LLM_MODEL, *LLM_FALLBACK_MODELS]
    for attempt in range(3):
        waits = {}
        for model in models:
            if waits and model == models[-1] and attempt < 2 and min(waits.values()) <= SHORT_WAIT_SECONDS:
                break
            try:
                return client.chat.completions.create(model=model, **kwargs)
            except TEMPORARY as e:
                waits[model], last = _retry_after(e), e
                logger.warning(f"{model} failed with {type(e).__name__}, retry after {waits[model]}s")
            except APIStatusError as e:
                if e.status_code not in UNUSABLE:
                    raise
                waits[model], last = float("inf"), e
                logger.warning(f"{model} refused the request with {e.status_code}")
        wait = min(waits.values())
        if attempt == 2 or wait > MAX_WAIT_SECONDS:
            raise last
        time.sleep(wait + 0.5)
