"""Behavior change checks: periods, arithmetic and flag rules (no database)."""

from datetime import datetime, timedelta, timezone

import pytest

from services import behavior_change as bc


# ── Periods ────────────────────────────────────────────────────────────────


NOW = datetime(2026, 11, 28, 14, 37, 12)


@pytest.mark.parametrize("window,length", [
    ("24h", timedelta(hours=24)), ("7d", timedelta(days=7)),
    ("30d", timedelta(days=30)), ("90d", timedelta(days=90)),
])
def test_preset_compares_with_the_equal_period_before(window, length):
    p_from, c_from, c_to = bc.resolve_periods(window, now=NOW)
    assert c_to == datetime(2026, 11, 28, 14, 0)          # rounded down to the hour
    assert c_to - c_from == length
    assert c_from - p_from == length                       # previous: same length, adjacent


def test_preset_is_the_same_all_hour_long():
    a = bc.resolve_periods("7d", now=datetime(2026, 11, 28, 14, 0, 1))
    b = bc.resolve_periods("7d", now=datetime(2026, 11, 28, 14, 59, 59))
    assert a == b


def test_preset_accepts_an_explicit_end_with_offset():
    end = datetime(2026, 11, 28, 16, 30, tzinfo=timezone(timedelta(hours=2)))
    _, _, c_to = bc.resolve_periods("24h", to=end)
    assert c_to == datetime(2026, 11, 28, 14, 0)


def test_custom_uses_the_exact_bounds():
    f, t = datetime(2026, 11, 1, 9, 15), datetime(2026, 11, 3, 9, 15)
    p_from, c_from, c_to = bc.resolve_periods("custom", from_=f, to=t)
    assert (c_from, c_to) == (f, t)
    assert p_from == datetime(2026, 10, 30, 9, 15)


@pytest.mark.parametrize("kwargs", [
    {"window": "custom"},
    {"window": "custom", "from_": datetime(2026, 1, 2), "to": datetime(2026, 1, 1)},
    {"window": "custom", "from_": datetime(2024, 1, 1), "to": datetime(2026, 1, 1)},
    {"window": "12d"},
])
def test_bad_periods_are_rejected(kwargs):
    with pytest.raises(ValueError):
        bc.resolve_periods(**kwargs, now=NOW)


# ── Arithmetic ─────────────────────────────────────────────────────────────


def test_two_proportion_z_matches_the_textbook_value():
    # 68/4000 vs 120/4000: p = 0.0235, se = sqrt(p(1-p)(2/4000)) ≈ 0.003387
    z = bc.two_proportion_z(68, 4000, 120, 4000)
    assert z == pytest.approx(3.838, abs=0.01)


def test_two_proportion_z_edges():
    assert bc.two_proportion_z(0, 100, 0, 100) == 0.0
    assert bc.two_proportion_z(1, 0, 1, 10) is None


def test_welch_t():
    assert bc.welch_t(10, 2, 50, 12, 2, 50) == pytest.approx(5.0)
    assert bc.welch_t(10, 0, 50, 10, 0, 50) == 0.0
    assert bc.welch_t(10, 0, 50, 11, 0, 50) is None
    assert bc.welch_t(10, 1, 1, 11, 1, 50) is None


# ── Flag rules ─────────────────────────────────────────────────────────────


def test_error_rate_flagged_only_when_large_and_beyond_chance():
    big = bc._rate_check("error_rate", "error_rate", "Error rate", 68, 4000, 120, 4000, 1.0)
    assert big["flagged"] and big["change"] == 1.3
    assert big["previous"] == {"value": 1.7, "count": 68, "of": 4000}
    # Same +1.3 points on 100 events each side is within chance.
    small = bc._rate_check("error_rate", "error_rate", "Error rate", 2, 100, 3, 100, 1.0)
    assert not small["flagged"]
    # Beyond chance but below the minimum change.
    tiny = bc._rate_check("error_rate", "error_rate", "Error rate", 1000, 100000, 1300, 100000, 1.0)
    assert abs(tiny["z"]) >= 3 and not tiny["flagged"]


def test_share_checks_report_appeared_and_stopped():
    prev = {"tool_call": 500, "old_step": 40}
    cur = {"tool_call": 500, "guardrail_redacted": 84, "rare": 2}
    checks = {c["key"]: c for c in bc._share_checks("event_type", "{key}", prev, cur, "events")}
    assert checks["guardrail_redacted"]["kind"] == "appeared" and checks["guardrail_redacted"]["flagged"]
    assert checks["rare"]["kind"] == "appeared" and not checks["rare"]["flagged"]   # below 5
    assert checks["old_step"]["kind"] == "stopped" and checks["old_step"]["flagged"]
    assert checks["tool_call"]["kind"] == "share"


def test_mean_check_needs_enough_sessions():
    prev = {"mean": 10.0, "sd": 1.0, "n": 9}
    cur = {"mean": 20.0, "sd": 1.0, "n": 50}
    assert not bc._mean_check("session_events", "Events per session", "events", prev, cur, 20)["flagged"]
    prev["n"] = 10
    check = bc._mean_check("session_events", "Events per session", "events", prev, cur, 20)
    assert check["flagged"] and check["change"] == 100.0


def test_describe_check():
    rate = bc._rate_check("error_rate", "error_rate", "Error rate of all events", 68, 4000, 120, 4000, 1.0)
    assert bc.describe_check(rate) == "Error rate of all events: 1.7% → 3.0%"


# ── Composition with a fake pool ───────────────────────────────────────────


class _Pool:
    """Answers each query by a word in its SQL."""

    def __init__(self, types, transitions=(), sessions=(), versions=()):
        self.answers = {"event_type, COUNT": types, "JOIN events p": transitions,
                        "STDDEV_SAMP": sessions, "agent_version": versions}

    async def fetch(self, sql, *args):
        for marker, rows in self.answers.items():
            if marker in sql:
                return list(rows)
        return []   # action_breakdown


def _types(prev_n, cur_n, prev_err=0, cur_err=0):
    return [
        {"cur": False, "event_type": "step", "n": prev_n, "errors": 0},
        {"cur": True, "event_type": "step", "n": cur_n, "errors": 0},
        {"cur": False, "event_type": "tool_error", "n": prev_err, "errors": prev_err},
        {"cur": True, "event_type": "tool_error", "n": cur_err, "errors": cur_err},
    ]


async def _run(pool):
    return await bc.behavior_change(pool, "t", "a", "7d", now=NOW)


async def test_too_few_events_is_reported_not_compared():
    out = await _run(_Pool(_types(50, 500)))
    assert out["status"] == "insufficient_data"
    assert out["previous"]["events"] == 50 and out["checks"] == []
    assert "at least 100 events" in out["message"]


async def test_result_lists_measured_checks_and_is_repeatable():
    pool = _Pool(
        _types(3932, 3880, prev_err=68, cur_err=120),
        versions=[{"cur": False, "version": "v12", "n": 4000, "first_seen": datetime(2026, 11, 14)},
                  {"cur": True, "version": "v13", "n": 4000, "first_seen": datetime(2026, 11, 21, 9)}],
    )
    first = await _run(pool)
    assert first == await _run(pool)                          # deterministic
    assert first["status"] == "ok"
    assert first["current"]["from"] == "2026-11-21T14:00:00Z"
    assert first["previous"]["from"] == "2026-11-14T14:00:00Z"
    err = next(c for c in first["checks"] if c["group"] == "error_rate")
    assert err["flagged"] and (err["previous"]["value"], err["current"]["value"]) == (1.7, 3.0)
    assert first["checks"][0]["flagged"]                      # flagged first
    assert first["summary"]["flagged"] == sum(c["flagged"] for c in first["checks"])
    v13 = next(c for c in first["context"] if c["metric"] == "Agent version v13")
    assert v13["new"] and v13["first_seen"] == "2026-11-21T09:00:00Z"
    assert first["rules"] is bc.RULES
