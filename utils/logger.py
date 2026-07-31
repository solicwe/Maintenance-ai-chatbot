import logging
import os
from logging.handlers import RotatingFileHandler
from typing import Optional

# Real stdlib logging keywords. These must be forwarded to the underlying
# logger as actual parameters — NOT stuffed into `extra=`, where a reserved
# LogRecord attribute like `exc_info` triggers a KeyError and crashes the log
# call on the very error it is trying to record.
_STD_LOG_KW = ("exc_info", "stack_info", "stacklevel")


def _std(kwargs: dict) -> dict:
    """Split off stdlib logging kwargs (forwarded as-is); the rest go to ``extra``."""
    passthru = {k: kwargs.pop(k) for k in list(kwargs) if k in _STD_LOG_KW}
    if kwargs:
        passthru["extra"] = kwargs
    return passthru


class MaintenanceLogger:
    def __init__(self, name: str = "maintenance_ai", log_dir: str = "logs"):
        self.log_dir = log_dir
        self.logger = logging.getLogger(name)
        self.logger.setLevel(logging.DEBUG)

        # Create logs directory if not exists
        os.makedirs(log_dir, exist_ok=True)

        # Remove existing handlers to avoid duplicates
        self.logger.handlers.clear()

        # Create formatters
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(funcName)s:%(lineno)d - %(message)s'
        )

        # File handlers with rotation (max 10MB per file, keep 5 backups)
        max_bytes = 10 * 1024 * 1024  # 10 MB
        backup_count = 5

        debug_handler = RotatingFileHandler(
            os.path.join(log_dir, "debug.log"),
            maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
        )
        debug_handler.setLevel(logging.DEBUG)
        debug_handler.setFormatter(formatter)

        info_handler = RotatingFileHandler(
            os.path.join(log_dir, "info.log"),
            maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
        )
        info_handler.setLevel(logging.INFO)
        info_handler.setFormatter(formatter)

        error_handler = RotatingFileHandler(
            os.path.join(log_dir, "error.log"),
            maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
        )
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(formatter)

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)

        # Add handlers
        self.logger.addHandler(debug_handler)
        self.logger.addHandler(info_handler)
        self.logger.addHandler(error_handler)
        self.logger.addHandler(console_handler)

    # *args are forwarded so printf-style calls — logger.warning("x %s", y) —
    # work like the stdlib logger instead of raising (they used to crash). Plain
    # f-string calls keep working too (args is just empty).
    def debug(self, message: str, *args, **kwargs):
        self.logger.debug(message, *args, **_std(kwargs))

    def info(self, message: str, *args, **kwargs):
        self.logger.info(message, *args, **_std(kwargs))

    def warning(self, message: str, *args, **kwargs):
        self.logger.warning(message, *args, **_std(kwargs))

    def error(self, message: str, *args, **kwargs):
        self.logger.error(message, *args, **_std(kwargs))

    def critical(self, message: str, *args, **kwargs):
        self.logger.critical(message, *args, **_std(kwargs))

    def log_user_query(self, query: str):
        self.info(f"USER_QUERY: {query}")

    def log_search_result(self, engine: str, query: str, result_length: int):
        self.info(f"SEARCH_{engine}: Query='{query}' Results={result_length}")

    def log_error_code(self, code: str, found: bool):
        status = "FOUND" if found else "NOT_FOUND"
        self.info(f"ERROR_CODE: {code} - {status}")

    def log_api_call(self, model: str, tokens_used: Optional[int] = None):
        msg = f"API_CALL: Model={model}"
        if tokens_used:
            msg += f" Tokens={tokens_used}"
        self.info(msg)

    def log_response_time(self, endpoint: str, duration_ms: float, **extra):
        """Log response time for performance tracking."""
        msg = f"PERF: {endpoint} took {duration_ms:.0f}ms"
        for k, v in extra.items():
            msg += f" {k}={v}"
        self.info(msg)

# Global logger instance
logger = MaintenanceLogger()
