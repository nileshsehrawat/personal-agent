"""Error logging without private text. Exception messages can quote a database row, a chat or a token,
so only the type and the places in the code are logged."""
import logging
import traceback


def log_failure(logger: logging.Logger, what: str, error: BaseException) -> None:
    frames = [f"{f.filename.rsplit('/app/', 1)[-1]}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__) if "/app/" in f.filename]
    logger.error(f"{what}: {type(error).__name__} at {' > '.join(frames[-6:]) or 'unknown'}")
