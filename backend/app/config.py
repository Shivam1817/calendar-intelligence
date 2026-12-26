import os


def get(name, default=""):
    return os.environ.get(name, default)


DATABASE_URL = get("DATABASE_URL", "sqlite:///./calendar_intelligence.db")
REDIS_URL = get("REDIS_URL", "")  # optional; app degrades gracefully without it
RATE_LIMIT_PER_MIN = int(get("RATE_LIMIT_PER_MIN", "120"))
POLLER_ENABLED = get("ENABLE_POLLER", "false").lower() == "true"
TOKEN_PRICE_PER_M = float(get("TOKEN_PRICE_PER_M", "0.15"))  # USD / 1M tokens, eval assumption
SANDBOX_MODE = get("SANDBOX_MODE", "auto")  # auto|docker|subprocess
EMBED_DIM = 256
