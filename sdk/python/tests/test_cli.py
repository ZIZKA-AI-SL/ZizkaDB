"""Tests for zizkadb CLI."""

from __future__ import annotations

import argparse
from unittest.mock import AsyncMock, patch

import pytest

from zizkadb import cli


def test_cli_demo_registers_subcommand():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    demo_p = sub.add_parser("demo")
    demo_p.set_defaults(func=cli.cmd_demo)
    args = parser.parse_args(["demo"])
    assert args.command == "demo"
    assert args.func is cli.cmd_demo


@pytest.mark.asyncio
async def test_run_support_order_delay_demo(monkeypatch):
    from zizkadb.demo_run import run_support_order_delay_demo

    mock_chain = AsyncMock()
    mock_chain.print = lambda: None

    mock_db = AsyncMock()
    mock_db.log = AsyncMock(
        side_effect=[
            type("R", (), {"event_id": "e1"})(),
            type("R", (), {"event_id": "e2"})(),
            type("R", (), {"event_id": "e3"})(),
        ]
    )
    mock_db.why = AsyncMock(return_value=mock_chain)
    mock_db.__aenter__ = AsyncMock(return_value=mock_db)
    mock_db.__aexit__ = AsyncMock(return_value=None)

    with patch("zizkadb.demo_run.ZizkaDB", return_value=mock_db):
        event_id = await run_support_order_delay_demo("http://localhost:8000")

    assert event_id == "e3"
    assert mock_db.log.call_count == 3
    mock_db.why.assert_awaited_once_with("e3")


def test_why_prints_the_chain(monkeypatch, capsys):
    from datetime import datetime, timezone

    from zizkadb.models import CausalChain, Event

    def event(i: int, name: str, parent: str | None) -> Event:
        return Event(
            event_id=f"e{i}", agent="bot", event=name, data={"step": i},
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc), sequence_no=i,
            parent_id=parent, session_id=None,
        )

    db = AsyncMock()
    db.why = AsyncMock(
        return_value=CausalChain("e2", 2, [event(1, "user_message", None), event(2, "tool_call", "e1")])
    )
    db.__aenter__ = AsyncMock(return_value=db)
    db.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(cli, "_client_from_env", lambda: db)

    cli.cmd_why(argparse.Namespace(event_id="e2", depth=50))

    out = capsys.readouterr().out
    assert "user_message" in out and "tool_call" in out
    assert "CausalChain(" not in out


def test_cli_impact_registers_subcommand():
    with patch("sys.argv", ["zizkadb", "impact", "evt-1", "--depth", "15"]), patch.object(
        cli, "cmd_impact"
    ) as mock_cmd:
        cli.main()
    mock_cmd.assert_called_once()
    args = mock_cmd.call_args.args[0]
    assert args.command == "impact"
    assert args.event_id == "evt-1"
    assert args.depth == 15


def test_impact_prints_the_tree(monkeypatch, capsys):
    from datetime import datetime, timezone

    from zizkadb.models import ImpactNode, ImpactTree

    def node(i: int, name: str, parent: str | None, depth: int) -> ImpactNode:
        return ImpactNode(
            event_id=f"e{i}", agent="bot", event=name, data={"step": i},
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc), sequence_no=i,
            parent_id=parent, session_id=None, depth=depth,
        )

    db = AsyncMock()
    db.impact = AsyncMock(
        return_value=ImpactTree(
            "e1", 2, [node(1, "user_message", None, 0), node(2, "tool_call", "e1", 1)]
        )
    )
    db.__aenter__ = AsyncMock(return_value=db)
    db.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(cli, "_client_from_env", lambda: db)

    cli.cmd_impact(argparse.Namespace(event_id="e1", depth=15))

    db.impact.assert_awaited_once_with("e1", depth=15)
    out = capsys.readouterr().out
    assert "user_message" in out and "tool_call" in out
    assert "ImpactTree(" not in out
