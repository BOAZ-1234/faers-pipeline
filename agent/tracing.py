"""Langfuse tracing for the agent — one dossier run = one trace.

    Trace  "dossier: <ingredient> × <pt>"
      ├ span  collect_detail / route / collect_internal / collect_external / verify ...
      └ generation  draft (LLM call: model, prompt, output, token usage)

Enabled automatically when LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY are set
(read from the repo-root .env if present). Set AGENT_TRACE=0 to disable (tests do).
Without keys or without the langfuse package every helper is a no-op, so the
agent runs the same with or without tracing.

langfuse must be 3.x (same pin as silver/drug_dict/requirements.txt).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:  # dotenv is optional
    pass

# langfuse 3.x reads LANGFUSE_HOST only; .env may use LANGFUSE_BASE_URL
if "LANGFUSE_BASE_URL" in os.environ and "LANGFUSE_HOST" not in os.environ:
    os.environ["LANGFUSE_HOST"] = os.environ["LANGFUSE_BASE_URL"]

_client: Any = None
_checked = False


def _lf():
    """Return a Langfuse client, or None if tracing is off/unavailable."""
    global _client, _checked
    if _checked:
        return _client
    _checked = True
    if os.environ.get("AGENT_TRACE", "1") == "0":
        return None
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return None
    try:
        from langfuse import get_client

        _client = get_client()
    except Exception:  # missing package / bad config → run untraced
        _client = None
    return _client


def enabled() -> bool:
    return _lf() is not None


class _Noop:
    def update(self, **_: Any) -> None:
        pass

    def update_trace(self, **_: Any) -> None:
        pass


@contextmanager
def span(name: str, input: Any = None) -> Iterator[Any]:
    lf = _lf()
    if lf is None:
        yield _Noop()
        return
    with lf.start_as_current_span(name=name, input=input) as s:
        yield s


@contextmanager
def generation(name: str, model: str, input: Any = None) -> Iterator[Any]:
    lf = _lf()
    if lf is None:
        yield _Noop()
        return
    with lf.start_as_current_generation(name=name, model=model, input=input) as g:
        yield g


def flush() -> None:
    lf = _lf()
    if lf is not None:
        lf.flush()


def trace_url() -> Optional[str]:
    lf = _lf()
    if lf is None:
        return None
    try:
        return lf.get_trace_url()
    except Exception:
        return None
