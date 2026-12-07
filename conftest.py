"""Pytest bootstrap shared by tests/ and features/*/tests/: the project root is importable (pytest puts this
file's folder on sys.path) and request traces go to a temp dir, never into the repository's logs/."""

import os
import tempfile

# Must run before shields.tracer is imported; assigned (not defaulted) so a JIRA_TRACE_LOG_DIR in the developer's
# environment can never receive test traces
os.environ["JIRA_TRACE_LOG_DIR"] = tempfile.mkdtemp(prefix="jira_trace_")
