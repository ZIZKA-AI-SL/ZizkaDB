"""timestamptz values reach Postgres as UTC whatever the server's clock is."""

import time
from datetime import datetime, timedelta, timezone

import pytest

from db.connection import decode_timestamptz, encode_timestamptz

UTC = timezone.utc


@pytest.fixture
def madrid_clock(monkeypatch):
    """A process whose local time is not UTC (Europe/Madrid, UTC+1 in winter)."""
    monkeypatch.setenv("TZ", "Europe/Madrid")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_naive_is_utc(madrid_clock):
    naive = datetime(2026, 11, 12, 14, 0)
    assert encode_timestamptz(naive) == encode_timestamptz(naive.replace(tzinfo=UTC))


def test_aware_keeps_its_instant():
    plus_one = datetime(2026, 11, 12, 15, 0, tzinfo=timezone(timedelta(hours=1)))
    assert decode_timestamptz(encode_timestamptz(plus_one)) == datetime(2026, 11, 12, 14, 0, tzinfo=UTC)


def test_round_trip_keeps_microseconds():
    value = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
    assert decode_timestamptz(encode_timestamptz(value)) == value
    assert encode_timestamptz(datetime(2000, 1, 1, tzinfo=UTC)) == (0,)


def test_infinity_matches_asyncpg():
    assert encode_timestamptz(datetime.max) == (2**63 - 1,)
    assert encode_timestamptz(datetime.min) == (-(2**63),)
    assert decode_timestamptz((2**63 - 1,)) == datetime.max
    assert decode_timestamptz((-(2**63),)) == datetime.min


@pytest.mark.postgres
async def test_pool_reads_naive_values_as_utc(pg_db, madrid_clock):
    naive = datetime(2026, 11, 12, 14, 0)
    assert await pg_db.fetchval("SELECT ($1::timestamptz AT TIME ZONE 'UTC')::text", naive) == "2026-11-12 14:00:00"
    assert await pg_db.fetchval("SELECT '2026-11-12 14:00+00'::timestamptz") == naive.replace(tzinfo=UTC)


@pytest.mark.postgres
async def test_timeline_window_is_utc_on_a_non_utc_server(pg_db, madrid_clock):
    """The report found no events on a UTC+1 server: its window moved an hour."""
    from services import timeline
    from services.event_write import write_event

    tenant = str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('t') RETURNING tenant_id"))
    at = datetime(2026, 11, 12, 14, 30, tzinfo=UTC)
    await write_event(tenant_id=tenant, agent="bot", event="step", data={}, occurred_at=at)

    body = await timeline.build_timeline(
        pg_db, tenant, "bot", datetime(2026, 11, 12, 14, 0), datetime(2026, 11, 12, 15, 0)
    )
    assert body["total"] == 1
