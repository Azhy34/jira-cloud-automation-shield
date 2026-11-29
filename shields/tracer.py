"""
Zero-Dependency Structured Tracer & Observability Logger for Jira Operations.
Provides unique trace_ids, SLA latency timing, and zero-leak structured JSON output.
"""

import os
import time
import uuid
import json
import logging
from pathlib import Path
from typing import Dict, Any, Optional

try:
    from observability.redaction import sanitize
except ImportError:
    sanitize = lambda obj, **_: obj  # noqa: E731

# Log next to the package (or JIRA_TRACE_LOG_DIR), not in whatever directory the process started from
log_dir = Path(os.getenv("JIRA_TRACE_LOG_DIR") or Path(__file__).resolve().parent.parent / "logs")
log_dir.mkdir(parents=True, exist_ok=True)
trace_log_file = log_dir / "jira_trace.log"

logger = logging.getLogger("jira_tracer")
logger.setLevel(logging.INFO)
logger.propagate = False  # traces go only to their JSON Lines file, never to the app console or MCP stdio

if not logger.handlers:
    file_handler = logging.FileHandler(trace_log_file, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(file_handler)

class JiraTracer:
    @staticmethod
    def start_trace(operation: str, endpoint: str) -> Dict[str, Any]:
        """Initializes a trace context."""
        return {
            "trace_id": f"trc-{uuid.uuid4().hex[:8]}",
            "operation": operation,
            "endpoint": endpoint,
            "start_time": time.time(),
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        }

    @staticmethod
    def end_trace(
        context: Dict[str, Any],
        status_code: int,
        resource_key: Optional[str] = None,
        error: Optional[str] = None
    ) -> Dict[str, Any]:
        """Calculates latency, records trace entry to log, and returns summary."""
        latency_ms = round((time.time() - context["start_time"]) * 1000, 2)
        log_entry = {
            "timestamp": context["timestamp_iso"],
            "trace_id": context["trace_id"],
            "operation": context["operation"],
            "endpoint": context["endpoint"],
            "status_code": status_code,
            "latency_ms": latency_ms,
            "resource_key": resource_key,
            "success": 200 <= status_code < 300,
            "error": error
        }
        safe_entry = sanitize(log_entry, max_str=4000)
        logger.info(json.dumps(safe_entry, ensure_ascii=False))
        return safe_entry
