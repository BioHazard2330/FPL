import inspect
import re

from fpl_agent.monitoring.api import API_BUILDERS


def test_no_builder_waits_on_a_context_it_never_reads():
    """A builder left at the default needs_context waits for the full dashboard context (60-130s cold) before it runs
    (2026-12-05: the chip calendar, commentary and seven others waited for data they never read)."""
    offenders = []
    for name, fn in API_BUILDERS.items():
        if not getattr(fn, "needs_context", True):
            continue
        first = next(iter(inspect.signature(fn).parameters), None)
        body = inspect.getsource(fn).split("\n", 1)[1]
        if first is None or not re.search(rf"\b{first}\b", body):
            offenders.append(name)
    assert offenders == []
