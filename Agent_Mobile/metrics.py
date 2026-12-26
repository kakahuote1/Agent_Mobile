"""Request-local timings. No page content, identifiers or user input is retained."""

from contextvars import ContextVar
from time import perf_counter

current = ContextVar("mobile_timing", default=None)


def add(name, milliseconds):
    stats = current.get()
    if stats is not None:
        stats[name] = round(stats.get(name, 0) + milliseconds, 3)


def measured(func, kwargs, start):
    entered = perf_counter()
    state = {"queue_ms": round((entered - start) * 1000, 3)}
    token = current.set(state)
    try:
        result = func(**kwargs)
        data = result[0] if isinstance(result, tuple) else result
        state["service_ms"] = round((perf_counter() - start) * 1000, 3)
        data["timing"] = state.copy()
        return result
    finally:
        current.reset(token)
