"""运维日志配置测试：控制台 + 按天文件（保留 7 天）。"""

import logging
from logging.handlers import TimedRotatingFileHandler

from app.infra.logging_setup import LOG_RETENTION_DAYS, configure_logging


def _file_handlers():
    return [
        h
        for h in logging.getLogger().handlers
        if isinstance(h, TimedRotatingFileHandler)
    ]


def test_configure_logging_creates_dir_and_daily_file_handler(tmp_path):
    log_dir = tmp_path / "logs"
    log_path = configure_logging(log_dir)

    assert log_path == log_dir / "app.log"
    assert log_dir.is_dir()
    handlers = _file_handlers()
    assert len(handlers) == 1
    handler = handlers[0]
    assert handler.baseFilename == str(log_path.resolve())
    assert handler.when == "MIDNIGHT"
    assert handler.backupCount == LOG_RETENTION_DAYS == 7
    assert handler.encoding == "utf-8"


def test_configure_logging_adds_console_handler(tmp_path):
    configure_logging(tmp_path)
    handlers = logging.getLogger().handlers
    assert any(
        type(h) is logging.StreamHandler for h in handlers
    ), "应有一个普通 StreamHandler 写控制台"


def test_configure_logging_writes_messages_to_file(tmp_path):
    log_path = configure_logging(tmp_path)
    logging.getLogger("app.test").warning("候选失败 queryid=42 boom")

    content = log_path.read_text(encoding="utf-8")
    assert "WARNING" in content
    assert "app.test" in content
    assert "候选失败 queryid=42 boom" in content


def test_configure_logging_is_idempotent(tmp_path):
    configure_logging(tmp_path)
    configure_logging(tmp_path)
    assert len(_file_handlers()) == 1, "重复调用不应叠加 handler"

    log_path = configure_logging(tmp_path)
    logging.getLogger("app.test").info("只写一次")
    assert log_path.read_text(encoding="utf-8").count("只写一次") == 1
