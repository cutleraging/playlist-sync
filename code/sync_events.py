"""Atomic, line-oriented output shared by concurrent desktop workers."""
import json
import sys
import threading
from typing import Any

_OUTPUT_LOCK = threading.Lock()


def write_line(value: str) -> None:
    with _OUTPUT_LOCK:
        sys.stdout.write(value + "\n")
        sys.stdout.flush()


def emit(event: str, **details: Any) -> None:
    write_line("APP_EVENT\t" + json.dumps({"event": event, **details}, ensure_ascii=False))
