"""命令行入口：python -m app.cli run"""

import argparse
import asyncio
import sys
from collections.abc import Sequence

from app.config import get_settings
from app.infra.logging_setup import configure_logging
from app.service.discovery import DiscoveryAlreadyRunningError, execute_discovery


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("run", help="执行一次巡检（发现阶段）")
    args = parser.parse_args(argv)

    if args.command == "run":
        configure_logging(get_settings().log_dir)
        try:
            report = asyncio.run(execute_discovery())
        except DiscoveryAlreadyRunningError as exc:
            print(f"已有巡检在运行：{exc}", file=sys.stderr)
            return 2
        print(
            f"run #{report.run_id} {report.status}: "
            f"candidates={report.candidate_count} "
            f"snapshots={report.snapshot_count} "
            f"tasks={report.task_count} "
            f"failed={report.failed_count}"
        )
        if report.error_kind is not None:
            print(f"error: {report.error_kind}: {report.error_detail}", file=sys.stderr)
        return 0 if report.status in ("completed", "partial_failed") else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
