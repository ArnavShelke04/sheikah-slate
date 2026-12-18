import os
import tempfile

# Must be set before app.config is imported so the test DB never touches data/.
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="tourism-test-"), "test.db")
os.environ["MOCK_MODE"] = "false"

from app.db import init_db  # noqa: E402

init_db()
