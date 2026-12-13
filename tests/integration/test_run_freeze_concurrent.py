"""锁目录、多 run 哨兵与 heartbeat 的并发回归。"""

from __future__ import annotations

import threading
import time

import pytest

from core import run_freeze


def test_overlapping_directory_locks_never_unlock_each_other(tmp_path):
    lock_dir = tmp_path / "freeze-locks"
    a_entered = threading.Event()
    b_entered = threading.Event()
    release_a = threading.Event()
    release_b = threading.Event()

    def runner(entered, release):
        with run_freeze.cross_process_frozen(lock_dir):
            entered.set()
            assert release.wait(5)

    a = threading.Thread(target=runner, args=(a_entered, release_a))
    b = threading.Thread(target=runner, args=(b_entered, release_b))
    a.start()
    assert a_entered.wait(2)
    b.start()
    assert b_entered.wait(2)
    assert len(list(lock_dir.glob("*.lock"))) == 2

    release_a.set()
    a.join(2)
    assert not a.is_alive()
    assert run_freeze.file_frozen(lock_dir) is True
    assert len(list(lock_dir.glob("*.lock"))) == 1

    release_b.set()
    b.join(2)
    assert not b.is_alive()
    assert run_freeze.file_frozen(lock_dir) is False
    assert not list(lock_dir.glob("*.lock"))


def test_directory_lock_heartbeat_prevents_false_stale(tmp_path, monkeypatch):
    lock_dir = tmp_path / "freeze-locks"
    monkeypatch.setattr(run_freeze, "_STALE_SECONDS", 0.25)
    monkeypatch.setattr(run_freeze, "_HEARTBEAT_SECONDS", 0.05)
    with run_freeze.cross_process_frozen(lock_dir):
        time.sleep(0.35)
        assert run_freeze.file_frozen(lock_dir) is True
    assert run_freeze.file_frozen(lock_dir) is False


def test_explicit_existing_file_without_suffix_uses_legacy_semantics(tmp_path):
    target = tmp_path / "run_freeze"
    target.write_text("legacy-sentinel", encoding="utf-8")
    with run_freeze.cross_process_frozen(target):
        assert target.is_file()
        assert run_freeze.file_frozen(target) is True
    assert not target.exists()


def test_default_freeze_directory_occupied_by_file_fails_fast(tmp_path, monkeypatch):
    target = tmp_path / "run_freeze"
    target.write_text("do-not-delete", encoding="utf-8")
    monkeypatch.delenv(run_freeze._FREEZE_FILE_ENV, raising=False)
    monkeypatch.setenv(run_freeze._FREEZE_DIR_ENV, str(target))
    with pytest.raises(RuntimeError, match="freeze directory"), run_freeze.cross_process_frozen():
        pass
    assert target.read_text(encoding="utf-8") == "do-not-delete"


def test_environment_file_lock_without_suffix_keeps_legacy_semantics(tmp_path, monkeypatch):
    target = tmp_path / "legacy-sentinel"
    monkeypatch.setenv(run_freeze._FREEZE_FILE_ENV, str(target))
    with run_freeze.cross_process_frozen():
        assert target.is_file()
        assert run_freeze.file_frozen() is True
    assert not target.exists()


def test_immutable_market_skips_cross_process_sentinel(tmp_path, monkeypatch):
    lock_dir = tmp_path / "freeze-locks"
    monkeypatch.setenv(run_freeze._FREEZE_DIR_ENV, str(lock_dir))

    class Market:
        immutable = True

    with run_freeze.research_run_frozen(Market()):
        assert run_freeze.is_frozen() is True
        assert not lock_dir.exists()
    assert run_freeze.is_frozen() is False
