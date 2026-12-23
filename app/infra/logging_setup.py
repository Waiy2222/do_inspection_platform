"""运维日志配置：控制台 + 按天文件（保留 7 天，design 13.8）。"""

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

LOG_RETENTION_DAYS = 7
_DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
_HANDLER_TAG = "_app_ops_handler"


def configure_logging(
    log_dir: str | Path | None = None, *, level: int = logging.INFO
) -> Path:
    """配置根 logger：控制台 + 按天轮转文件；重复调用不会叠加 handler。"""
    directory = Path(log_dir) if log_dir is not None else _DEFAULT_LOG_DIR
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "app.log"

    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_TAG, False):
            root.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    file_handler = TimedRotatingFileHandler(
        log_path,
        when="midnight",
        backupCount=LOG_RETENTION_DAYS,
        encoding="utf-8",
        delay=True,
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    for handler in (file_handler, console_handler):
        setattr(handler, _HANDLER_TAG, True)

    root.setLevel(level)
    root.addHandler(console_handler)
    root.addHandler(file_handler)
    return log_path
