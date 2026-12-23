"""services/vector_search: the pgvector query, its scoping and settings."""

import pytest

from services import vector_search
from services.vector_search import nearest_events, pgvector_literal, supports_iterative_scan


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.executed: list[str] = []
        self.fetched: list[tuple] = []

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, *args):
        self.executed.append(sql)

    async def fetch(self, sql, *args):
        self.fetched.append((sql, args))
        return self.rows


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


@pytest.mark.parametrize(
    "version, expected",
    [("0.8.0", True), ("0.8.1", True), ("0.10.2", True), ("1.0", True), ("0.7.4", False), ("", False), (None, False), ("x", False)],
)
def test_supports_iterative_scan(version, expected):
    assert supports_iterative_scan(version) is expected


def test_literal_is_pgvector_text_form():
    assert pgvector_literal([0.5, -1, 2.25]) == "[0.5,-1.0,2.25]"


async def test_tenant_search_scopes_by_tenant_and_converts_distance(monkeypatch):
    monkeypatch.setattr(vector_search, "_iterative_scan", True)
    conn = _Conn([{"event_id": "b", "distance": 0.3}, {"event_id": "a", "distance": 0.1}])

    hits = await nearest_events(_Pool(conn), "tenant-1", [0.1, 0.2], agent=None, limit=5)

    # Cosine similarity, best first (relaxed_order may return them unsorted).
    assert hits == [("a", pytest.approx(0.9)), ("b", pytest.approx(0.7))]
    sql, args = conn.fetched[0]
    assert "tenant_id = $2" in sql and "agent_id" not in sql
    assert args == ("[0.1,0.2]", "tenant-1", 5)
    assert "SET LOCAL hnsw.iterative_scan = relaxed_order" in conn.executed
    assert "SET LOCAL plan_cache_mode = force_custom_plan" in conn.executed
    assert "SET LOCAL hnsw.ef_search = 40" in conn.executed


async def test_agent_search_adds_the_agent_filter(monkeypatch):
    monkeypatch.setattr(vector_search, "_iterative_scan", True)
    conn = _Conn([])

    await nearest_events(_Pool(conn), "tenant-1", [0.0], agent="bot", limit=3)

    sql, args = conn.fetched[0]
    assert "tenant_id = $2" in sql and "agent_id = $4" in sql
    assert args == ("[0.0]", "tenant-1", 3, "bot")


async def test_old_pgvector_skips_iterative_scan(monkeypatch):
    monkeypatch.setattr(vector_search, "_iterative_scan", False)
    conn = _Conn([])

    await nearest_events(_Pool(conn), "t", [0.0], agent=None, limit=1)

    assert not any("iterative_scan" in s for s in conn.executed)


@pytest.mark.parametrize("value, expected", [("100", 100), ("5", 10), ("5000", 1000), ("nope", 40)])
def test_ef_search_is_bounded(monkeypatch, value, expected):
    monkeypatch.setenv("VECTOR_EF_SEARCH", value)
    assert vector_search.ef_search() == expected
