"""运行期数据冻结：进程内计数 + 跨进程每 run 哨兵。

回测期间顺延行情/指标写任务。实时 WAL 研究输入需要跨进程协议；不可变
快照不冻结主库。旧式单文件路径保留兼容，新默认使用锁目录，避免并发 run
互相覆盖或删除哨兵。
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

_lock = threading.Lock()
_active_backtest_runs = 0


def acquire() -> None:
    global _active_backtest_runs
    with _lock:
        _active_backtest_runs += 1


def release() -> None:
    global _active_backtest_runs
    with _lock:
        _active_backtest_runs = max(0, _active_backtest_runs - 1)


def is_frozen() -> bool:
    with _lock:
        return _active_backtest_runs > 0


def active_count() -> int:
    with _lock:
        return _active_backtest_runs


@contextmanager
def frozen_writes():
    """进入进程内冻结，异常退出也恢复计数。"""
    acquire()
    try:
        yield
    finally:
        release()


_STALE_SECONDS = 6 * 3600
_HEARTBEAT_SECONDS = 60.0
_FREEZE_FILE_ENV = "TREND_QUANT_FREEZE_FILE"
_FREEZE_DIR_ENV = "TREND_QUANT_FREEZE_DIR"


def freeze_file_path():
    """旧式单文件路径（测试和既有调用方仍可显式使用）。"""
    override = os.environ.get(_FREEZE_FILE_ENV)
    if override:
        return Path(override)
    from core.paths import data_dir

    return data_dir() / "run_freeze.lock"


def freeze_dir_path():
    override = os.environ.get(_FREEZE_DIR_ENV)
    if override:
        return Path(override)
    from core.paths import data_dir

    return data_dir() / "run_freeze"


def _default_target() -> Path:
    # 旧环境变量存在时优先保留单文件语义；否则使用并发安全目录。
    override = os.environ.get(_FREEZE_FILE_ENV)
    return Path(override) if override else freeze_dir_path()


def _legacy_file_target(target: Path, *, explicit: bool) -> bool:
    override = os.environ.get(_FREEZE_FILE_ENV)
    if override and target.resolve() == Path(override).resolve():
        return True
    return target.suffix == ".lock" or (
        explicit and target.exists() and target.is_file()
    )


@contextmanager
def _legacy_cross_process_frozen(target: Path):
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{os.getpid()} {time.time():.0f}\n", encoding="utf-8")
    except OSError:
        # 历史契约：显式单文件哨兵失败不阻断批次。
        yield
        return
    try:
        yield
    finally:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


@contextmanager
def _directory_cross_process_frozen(target: Path):
    try:
        target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            raise OSError("freeze target is not a directory")
        sentinel = target / f"{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex}.lock"
        with sentinel.open("x", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()} {threading.get_ident()} {time.time():.0f}\n")
    except OSError as exc:
        # 新协议不能静默丢失跨进程保护；调用方必须看到失败。
        raise RuntimeError(f"unable to acquire cross-process freeze directory: {target}") from exc

    stop = threading.Event()

    def heartbeat() -> None:
        while not stop.wait(_HEARTBEAT_SECONDS):
            try:
                os.utime(sentinel, None)
            except OSError:
                return

    thread = threading.Thread(target=heartbeat, daemon=True, name="research-freeze-heartbeat")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)
        try:
            sentinel.unlink(missing_ok=True)
        except OSError:
            pass


def cross_process_frozen(path=None):
    """使用跨进程冻结；目录为新协议，既存单文件按旧语义处理。"""
    target = Path(path) if path is not None else _default_target()
    if _legacy_file_target(target, explicit=path is not None):
        return _legacy_cross_process_frozen(target)
    return _directory_cross_process_frozen(target)


def _legacy_file_frozen(target: Path) -> bool:
    try:
        stat = target.stat()
    except OSError:
        return False
    return (time.time() - stat.st_mtime) < _STALE_SECONDS


def _directory_frozen(target: Path) -> bool:
    try:
        sentinels = list(target.glob("*.lock"))
    except OSError:
        return False
    now = time.time()
    frozen = False
    for sentinel in sentinels:
        try:
            fresh = (now - sentinel.stat().st_mtime) < _STALE_SECONDS
        except OSError:
            continue
        if fresh:
            frozen = True
        else:
            try:
                sentinel.unlink(missing_ok=True)
            except OSError:
                pass
    return frozen


def file_frozen(path=None) -> bool:
    target = Path(path) if path is not None else _default_target()
    if _legacy_file_target(target, explicit=path is not None):
        frozen = _legacy_file_frozen(target)
    else:
        frozen = _directory_frozen(target)
    if path is None and not os.environ.get(_FREEZE_FILE_ENV) and not frozen:
        # 过渡期仍识别旧的 data/run_freeze.lock，避免遗留进程漏检。
        frozen = _legacy_file_frozen(freeze_file_path())
    return frozen


def is_frozen_anywhere(path=None) -> bool:
    return is_frozen() or file_frozen(path)


@contextmanager
def research_run_frozen(market_db=None):
    """研究执行统一入口：WAL 跨进程冻结，immutable 快照仅进程内计数。"""
    if getattr(market_db, "immutable", False):
        with frozen_writes():
            yield
        return
    with frozen_writes(), cross_process_frozen():
        yield
