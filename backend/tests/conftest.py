"""每个测试用独立的临时数据库，避免持久化状态在用例之间串联。"""
from __future__ import annotations

import os
import tempfile

import pytest

_TMP_DIR = tempfile.mkdtemp(prefix="workbench-tests-")
_DB_PATH = os.path.join(_TMP_DIR, "workbench.sqlite3")
# 必须在测试模块导入 app.store 之前指定路径。
os.environ["WORKBENCH_DB"] = _DB_PATH


@pytest.fixture(autouse=True)
def isolated_store():
    # 注意：先导入 app.store 的测试模块持有同一个 store 单例；
    # 这里只重建数据库文件，单例按路径重新读取即可。
    import app.store as store_module

    path = store_module.store.path
    if path.exists():
        path.unlink()
    store_module.Store()
    yield store_module.store
