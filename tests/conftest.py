import os
import tempfile
from pathlib import Path

import pytest

# Must be set before app.config is imported so the test DB never touches data/.
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="tourism-test-"), "test.db")
os.environ["MOCK_MODE"] = "false"

from app.db import init_db  # noqa: E402

init_db()


def pytest_collection_modifyitems(config, items):
    path = Path(__file__).parent / "superseded.txt"
    if not path.exists():
        return
    ids = {line.split("#")[0].strip() for line in path.read_text().splitlines()}
    ids.discard("")
    skip = pytest.mark.skip(reason="superseded; see tests/superseded.txt")
    for item in items:
        if item.nodeid in ids:
            item.add_marker(skip)
