"""init_db 的默认库路径必须锚定项目根并支持 TREND_QUANT_HOME。

回归背景：``init_db`` 的默认参数曾是硬编码的 CWD 相对字符串
``"data/trend_quant.db"``，与 ``core/paths``「已消除 CWD 相对路径」的文档
相矛盾。后果是 ``TREND_QUANT_HOME`` 对主应用（``app.main`` 的无参
``init_db()``）完全失效——从非项目根目录启动会静默连到另一个库，
容器/多环境部署时尤其危险。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from core import paths
from data.storage import db as db_module


@pytest.fixture(autouse=True)
def _restore_singleton():
    """init_db 会改写进程级单例，用例前后都要还原，避免污染其他测试。"""
    db_module.reset_db_instance_for_tests()
    yield
    db_module.reset_db_instance_for_tests()


def test_default_db_path_follows_project_root() -> None:
    assert paths.default_db_path() == paths.data_dir() / "trend_quant.db"


def test_init_db_default_is_not_cwd_relative(tmp_path, monkeypatch, default_db_sandbox) -> None:
    """CWD 指向别处时，无参 init_db() 仍解析到"缺省库路径"、而非 CWD 下的相对路径。

    注：缺省库路径被 conftest 的会话沙箱指向临时目录（`_sandbox_default_db_path`）
    ——本用例原先直接 `init_db()` 会**打开并迁移生产库**（T001 核查发现：每次构造
    都 DROP+CREATE 一批 append-only 守卫触发器）。沙箱不改变本用例要断言的性质：
    路径由 project_root 派生、绝对、与 CWD 无关；锚定语义本身由
    `test_default_db_path_follows_project_root` 断言。
    """
    monkeypatch.chdir(tmp_path)
    db = db_module.init_db()
    assert db.db_path == default_db_sandbox
    assert db.db_path.is_absolute()
    assert tmp_path not in db.db_path.parents
    # 真实缺省路径同样不得是 CWD 相对（沙箱之外的性质）
    assert paths.default_db_path().is_absolute()
    assert tmp_path not in paths.default_db_path().parents


def test_init_db_honours_trend_quant_home(tmp_path, monkeypatch) -> None:
    """TREND_QUANT_HOME 覆盖必须对 app.main 走的无参路径同样生效。"""
    # 用真实 default_db_path（conftest 沙箱只替换模块内引用，这里显式还原），
    # 否则测的是沙箱路径而不是 TREND_QUANT_HOME 的解析。临时库很小，无害。
    monkeypatch.setattr(db_module, "default_db_path", paths.default_db_path)
    monkeypatch.setenv("TREND_QUANT_HOME", str(tmp_path))
    db = db_module.init_db()
    assert db.db_path == tmp_path / "data" / "trend_quant.db"


def test_init_db_explicit_path_wins(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TREND_QUANT_HOME", str(tmp_path / "ignored"))
    target = tmp_path / "explicit.db"
    db = db_module.init_db(target)
    assert db.db_path == target
