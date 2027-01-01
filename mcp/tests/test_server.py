"""
ZizkaDB MCP server — unit tests.

Tests cover the _api() helper and all @mcp.tool() functions using
mocked httpx responses. No running server or database required.
"""

from __future__ import annotations

import json
import pytest
import httpx
import importlib
import sys
from unittest.mock import AsyncMock, MagicMock, patch


# ── Helpers ────────────────────────────────────────────────────────────────

def _mock_response(status_code: int, body: dict | list) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.is_success = 200 <= status_code < 300
    resp.text = json.dumps(body)
    resp.json = MagicMock(return_value=body)
    return resp


def _patch_api(body: dict | list, status: int = 200):
    """Patch _api() to return a fixed response dict."""
    return patch(
        "zizkadb_mcp.server._api",
        new=AsyncMock(return_value=body if status < 400 else {"error": str(body), "status": status}),
    )


# ── _api helper ────────────────────────────────────────────────────────────

class TestApiHelper:
    @pytest.mark.asyncio
    async def test_returns_error_dict_when_key_missing(self, monkeypatch):
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "")
        from zizkadb_mcp.server import _api
        result = await _api("GET", "/events")
        assert "error" in result
        assert result["status"] == 401

    @pytest.mark.asyncio
    async def test_get_request(self, monkeypatch):
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        mock_resp = _mock_response(200, {"events": []})
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("GET", "/events")
        assert result == {"events": []}

    @pytest.mark.asyncio
    async def test_post_request(self, monkeypatch):
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        body = {"event_id": "abc", "timestamp": "2026-01-01T00:00:00Z", "sequence_no": 1}
        mock_resp = _mock_response(201, body)
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("POST", "/events", {"agent": "bot", "event": "e", "data": {}})
        assert result["event_id"] == "abc"

    @pytest.mark.asyncio
    async def test_error_response_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        mock_resp = _mock_response(401, {"detail": "Invalid API key"})
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("GET", "/events")
        assert "error" in result
        assert result["status"] == 401

    @pytest.mark.asyncio
    async def test_timeout_returns_error_dict(self, monkeypatch):
        """A timeout must return an error dict, not crash the tool."""
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectTimeout(""))

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("GET", "/events")
        assert "error" in result
        assert result["status"] == 0
        assert "error contacting" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_non_json_body_returns_error_dict(self, monkeypatch):
        """A 2xx response with a non-JSON body must not crash the tool."""
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.is_success = True
        mock_resp.text = "<html>Internal Server Error</html>"
        mock_resp.json = MagicMock(side_effect=ValueError("Expecting value"))
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("GET", "/events")
        assert "error" in result
        assert result["status"] == 200
        assert "non-JSON" in result["error"]

    @pytest.mark.asyncio
    async def test_error_with_empty_body_returns_error_dict(self, monkeypatch):
        """An error status with an empty body must still surface the error."""
        monkeypatch.setattr("zizkadb_mcp.server._KEY", "zizkadb_dev_local")
        mock_resp = MagicMock()
        mock_resp.status_code = 502
        mock_resp.is_success = False
        mock_resp.text = ""
        mock_resp.json = MagicMock(side_effect=ValueError("Expecting value"))
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("zizkadb_mcp.server.httpx.AsyncClient", return_value=mock_client):
            from zizkadb_mcp.server import _api
            result = await _api("GET", "/events")
        assert "error" in result
        assert result["status"] == 502
        assert result["error"] == "HTTP 502"


# ── log_event ──────────────────────────────────────────────────────────────

class TestLogEvent:
    @pytest.mark.asyncio
    async def test_logs_basic_event(self):
        expected = {"event_id": "evt-1", "timestamp": "2026-01-01T00:00:00Z", "sequence_no": 1}
        with _patch_api(expected):
            from zizkadb_mcp.server import log_event
            result = await log_event(agent="bot", event="tool_call", data={"tool": "search"})
        assert result["event_id"] == "evt-1"

    @pytest.mark.asyncio
    async def test_auto_session_and_parent_when_empty(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["body"] = body
            return {"event_id": "x", "timestamp": "t", "sequence_no": 1}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp import session_state
            from zizkadb_mcp.server import log_event

            session_state.reset_chain()
            await log_event(agent="bot", event="e", data={})

        assert captured["body"]["session_id"]
        assert "parent_id" not in captured["body"]

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import log_event

            await log_event(agent="bot", event="e2", data={})

        assert captured["body"]["parent_id"] == "x"

    @pytest.mark.asyncio
    async def test_includes_session_id_when_provided(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["body"] = body
            return {"event_id": "x", "timestamp": "t", "sequence_no": 1}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import log_event
            await log_event(agent="bot", event="e", data={}, session_id="sess-1")

        assert captured["body"]["session_id"] == "sess-1"


# ── search_memory ──────────────────────────────────────────────────────────

class TestSearchMemory:
    @pytest.mark.asyncio
    async def test_search_returns_results(self):
        expected = {"results": [{"event_id": "e1", "score": 0.9}]}
        with _patch_api(expected):
            from zizkadb_mcp.server import search_memory
            result = await search_memory(query="billing issue")
        assert result == expected

    @pytest.mark.asyncio
    async def test_agent_filter_included_when_provided(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["body"] = body
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import search_memory
            await search_memory(query="q", agent="support-bot")

        assert captured["body"]["agent"] == "support-bot"

    @pytest.mark.asyncio
    async def test_agent_filter_omitted_when_empty(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["body"] = body
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import search_memory
            await search_memory(query="q")

        assert "agent" not in captured["body"]


# ── get_context ────────────────────────────────────────────────────────────

class TestGetContext:
    @pytest.mark.asyncio
    async def test_returns_context_string(self):
        api_resp = {"context": "=== Agent Memory ===\n...\n=== End Memory ===\n", "event_count": 3}
        with _patch_api(api_resp):
            from zizkadb_mcp.server import get_context
            result = await get_context(agent="bot", task="answer billing question")
        assert "Agent Memory" in result

    @pytest.mark.asyncio
    async def test_returns_empty_string_when_no_context(self):
        with _patch_api({"context": "", "event_count": 0}):
            from zizkadb_mcp.server import get_context
            result = await get_context(agent="bot", task="something")
        assert result == ""

    @pytest.mark.asyncio
    async def test_error_response_returned_as_error_dict(self):
        with _patch_api({"error": "Embedding failed", "status": 400}, status=400):
            from zizkadb_mcp.server import get_context
            result = await get_context(agent="bot", task="task")
        # Errors are surfaced as a dict, not silently swallowed as an empty string
        assert isinstance(result, dict)
        assert "error" in result
        assert result["status"] == 400

    @pytest.mark.asyncio
    async def test_empty_body_error_returned_as_error_dict(self):
        """An empty error body ('') must not be falsy-swallowed."""
        async def capture(method, path, body=None):
            return {"error": "", "status": 502}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import get_context
            result = await get_context(agent="bot", task="task")
        assert isinstance(result, dict)
        assert "error" in result
        assert result["status"] == 502
        assert result["error"] == "HTTP 502"


# ── why ────────────────────────────────────────────────────────────────────

class TestWhy:
    @pytest.mark.asyncio
    async def test_returns_causal_chain(self):
        expected = {"event_id": "evt-5", "chain_length": 3, "chain": []}
        with _patch_api(expected):
            from zizkadb_mcp.server import why
            result = await why(event_id="evt-5")
        assert result["chain_length"] == 3

    @pytest.mark.asyncio
    async def test_url_encodes_event_id(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["path"] = path
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import why
            await why(event_id="evt with spaces")

        assert "evt+with+spaces" in captured["path"] or "evt%20with%20spaces" in captured["path"]


# ── impact ─────────────────────────────────────────────────────────────────

class TestImpact:
    @pytest.mark.asyncio
    async def test_returns_impact_tree(self):
        expected = {
            "event_id": "evt-5",
            "node_count": 2,
            "truncated": False,
            "depth_truncated": False,
            "nodes": [],
        }
        with _patch_api(expected) as api:
            from zizkadb_mcp.server import impact
            result = await impact(event_id="evt-5")
        assert result["node_count"] == 2
        assert api.await_args.args == ("GET", "/events/evt-5/impact?depth=10")

    @pytest.mark.asyncio
    async def test_custom_depth_and_url_encodes_event_id(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["method"] = method
            captured["path"] = path
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import impact
            await impact(event_id="a/b?c#d%e f", depth=25)

        assert captured["method"] == "GET"
        assert captured["path"] == "/events/a%2Fb%3Fc%23d%25e%20f/impact?depth=25"

    @pytest.mark.asyncio
    async def test_propagates_error_dict(self):
        with _patch_api("Event not found", status=404):
            from zizkadb_mcp.server import impact
            result = await impact(event_id="missing")
        assert result["status"] == 404
        assert "error" in result


# ── forget ─────────────────────────────────────────────────────────────────

class TestForget:
    @pytest.mark.asyncio
    async def test_sends_delete_with_filter(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["method"] = method
            captured["body"] = body
            return {"deleted_events": 3}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import forget
            result = await forget(filter_key="user_id", filter_value="user_123")

        assert captured["method"] == "DELETE"
        assert captured["body"]["filter_key"] == "user_id"
        assert captured["body"]["filter_value"] == "user_123"
        assert result["deleted_events"] == 3


# ── memory_diff ────────────────────────────────────────────────────────────

class TestMemoryDiff:
    @pytest.mark.asyncio
    async def test_returns_session_summary(self):
        expected = {"session_id": "sess-1", "event_count": 10, "has_errors": False}
        with _patch_api(expected):
            from zizkadb_mcp.server import memory_diff
            result = await memory_diff(session_id="sess-1")
        assert result["event_count"] == 10

    @pytest.mark.asyncio
    async def test_url_encodes_session_id(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["path"] = path
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import memory_diff
            await memory_diff(session_id="sess/with/slashes")

        assert "sess/with/slashes" not in captured["path"]


class TestVerifyChainAndSearchMode:
    @pytest.mark.asyncio
    async def test_verify_chain_calls_the_chain_route(self):
        captured = {}

        async def capture(method, path, body=None):
            captured["call"] = (method, path)
            return {"intact": True}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import verify_chain
            result = await verify_chain(agent="support bot")

        assert result == {"intact": True}
        assert captured["call"] == ("GET", "/events/chain?agent=support+bot")

    @pytest.mark.asyncio
    async def test_search_mode_sent_only_when_given(self):
        bodies = []

        async def capture(method, path, body=None):
            bodies.append(body)
            return {}

        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import search_memory
            await search_memory(query="q", mode="keyword")
            await search_memory(query="q")

        assert bodies[0]["mode"] == "keyword" and "mode" not in bodies[1]


class TestTelemetryEnv:
    """The install ping says where it runs, so CI runs are not counted."""

    _CI = (
        "CI", "CONTINUOUS_INTEGRATION", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI",
        "TRAVIS", "BUILDKITE", "JENKINS_URL", "TF_BUILD", "TEAMCITY_VERSION",
        "BITBUCKET_BUILD_NUMBER", "CODEBUILD_BUILD_ID", "DRONE", "APPVEYOR", "SEMAPHORE",
        "KUBERNETES_SERVICE_HOST",
    )

    def _clear(self, monkeypatch):
        for name in self._CI:
            monkeypatch.delenv(name, raising=False)

    def test_ci(self, monkeypatch):
        from zizkadb_mcp import server
        self._clear(monkeypatch)
        monkeypatch.setenv("GITLAB_CI", "true")
        assert server._detect_env() == "ci"

    def test_container(self, monkeypatch):
        from zizkadb_mcp import server
        self._clear(monkeypatch)
        monkeypatch.setattr(server.os.path, "exists", lambda p: p == "/run/.containerenv")
        assert server._detect_env() == "container"

    def test_machine_when_ci_is_false(self, monkeypatch):
        from zizkadb_mcp import server
        self._clear(monkeypatch)
        monkeypatch.setenv("CI", "0")
        monkeypatch.setattr(server.os.path, "exists", lambda p: False)
        assert server._detect_env() == "machine"


class TestGetBehaviorChange:
    @pytest.mark.asyncio
    async def test_defaults_to_seven_days(self):
        from zizkadb_mcp.server import get_behavior_change
        with _patch_api({"status": "ok", "checks": []}) as api:
            result = await get_behavior_change("support bot")
        assert result["status"] == "ok"
        api.assert_awaited_once_with("GET", "/agents/support%20bot/behavior-change?window=7d")

    @pytest.mark.asyncio
    async def test_custom_window_passes_bounds(self):
        from zizkadb_mcp.server import get_behavior_change
        with _patch_api({"status": "ok"}) as api:
            await get_behavior_change("bot", "custom", "2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z")
        path = api.await_args.args[1]
        assert "window=custom" in path and "from=2026-11-01" in path and "to=2026-11-08" in path


# ── Report, checks, oversight and people ───────────────────────────────────

def _capture():
    calls = []

    async def capture(method, path, body=None):
        calls.append({"method": method, "path": path, "body": body})
        return {"event_id": "e-1"}

    return calls, capture


class TestControlsTools:
    @pytest.mark.asyncio
    async def test_get_report_builds_query(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import get_report
            await get_report(agent="loan agent", from_="2026-11-01", to="2026-12-01", granularity="week")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/agents/loan%20agent/report?from=2026-11-01&to=2026-12-01&granularity=week"

    @pytest.mark.asyncio
    async def test_log_check_links_the_answer(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import log_check
            await log_check(agent="a", check="cites_source", passed=False, answer_id="ans-1", detail="no source")
        body = calls[0]["body"]
        assert body["event"] == "check" and body["parent_id"] == "ans-1"
        assert body["data"] == {"check": "cites_source", "passed": False, "detail": "no source"}

    @pytest.mark.asyncio
    async def test_get_suggestions_without_params(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import get_suggestions
            await get_suggestions(agent="a")
        assert calls[0]["path"] == "/agents/a/suggestions"

    @pytest.mark.asyncio
    async def test_log_review_is_a_child_of_the_decision(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import log_review
            await log_review(agent="a", decision_id="d-1", decision="overridden", reviewer="anna", reason="x")
        body = calls[0]["body"]
        assert body["event"] == "review" and body["parent_id"] == "d-1"
        assert body["data"] == {"decision": "overridden", "reviewer": "anna", "reason": "x"}

    @pytest.mark.asyncio
    async def test_log_review_rejects_unknown_decision_without_calling(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import log_review
            result = await log_review(agent="a", decision_id="d", decision="maybe", reviewer="anna")
        assert result["status"] == 400 and calls == []

    @pytest.mark.asyncio
    async def test_read_tools_hit_compliance_paths(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import agent_status, export_subject, get_accuracy, get_changes, get_oversight
            await agent_status(agent="a")
            await get_oversight(agent="a", from_="2026-11-01")
            await get_accuracy(agent="a")
            await get_changes(agent="a")
            await export_subject(subject_id="cust/42")
        assert [c["path"] for c in calls] == [
            "/compliance/agents/a/status",
            "/compliance/agents/a/oversight?from=2026-11-01",
            "/compliance/agents/a/accuracy?group_by=group",
            "/compliance/agents/a/changes",
            "/compliance/subjects/cust%2F42/export",
        ]

    @pytest.mark.asyncio
    async def test_forget_by_metadata(self):
        calls, capture = _capture()
        with patch("zizkadb_mcp.server._api", new=capture):
            from zizkadb_mcp.server import forget
            await forget(filter_key="subject_id", filter_value="cust-42", field="metadata")
        assert calls[0]["body"] == {"filter_key": "subject_id", "filter_value": "cust-42", "field": "metadata"}
