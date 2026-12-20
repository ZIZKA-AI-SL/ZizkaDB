"""Deeply nested data is a 400, not a RecursionError (a 500)."""

import pytest
from fastapi import HTTPException

from services import event_write


def nested(levels, wrap):
    value = 1
    for _ in range(levels):
        value = wrap(value)
    return value


@pytest.mark.parametrize("wrap", [lambda v: {"a": v}, lambda v: [v]])
@pytest.mark.parametrize("field", ["data", "metadata"])
async def test_too_deep_is_400(monkeypatch, wrap, field):
    monkeypatch.setattr(event_write, "get_pool", lambda: pytest.fail("touched the DB"))
    fields = {"data": {}, field: {"x": nested(3000, wrap)}}
    with pytest.raises(HTTPException) as exc:
        await event_write.write_event(tenant_id="t", agent="bot", event="e", **fields)
    assert exc.value.status_code == 400
    assert "nested" in exc.value.detail


def test_normal_nesting_is_fine():
    event_write.check_storable({"x": nested(150, lambda v: {"a": v})}, "data")
