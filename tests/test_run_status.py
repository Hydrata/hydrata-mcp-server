"""TASK-4098 / TASK-4114: get_run_status says what to relay, and can wait."""

import json

import httpx
import pytest
import respx

from tests.helpers import BASE

pytestmark = pytest.mark.asyncio


def _status(**kw):
    base = {
        "id": 9,
        "status": "computing",
        "progress_pct": None,
        "eta_seconds": None,
        "error_message": None,
        "compute_backend": "batch",
        "status_detail": None,
    }
    base.update(kw)
    return httpx.Response(200, json=base)


class TestProgressLine:
    @respx.mock
    async def test_progress_line_has_stage_percent_and_eta(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(progress_pct=42.4, eta_seconds=780))
        data = json.loads(await _server.get_run_status(run_id=9))
        line = data["say_to_user"]
        assert "computing" in line and "42%" in line and "about 13 min" in line

    @respx.mock
    async def test_progress_line_before_first_progress_is_not_a_stall(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status())
        line = json.loads(await _server.get_run_status(run_id=9))["say_to_user"]
        assert "preparing its inputs" in line and "not a stall" in line

    @respx.mock
    async def test_progress_line_without_eta_says_so(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(progress_pct=5))
        line = json.loads(await _server.get_run_status(run_id=9))["say_to_user"]
        assert "5%" in line and "not yet estimated" in line

    @pytest.mark.parametrize(
        "status,expect",
        [
            ("complete", "is complete"),
            ("error", "failed: <untrusted-data>boom</untrusted-data>"),  # MCP-3: the message is data
            ("cancelled", "was cancelled"),
            ("queued", "is queued"),
        ],
    )
    @respx.mock
    async def test_progress_line_terminal_and_queued(self, _server, status, expect):
        respx.get(f"{BASE}/runs/9/status/").mock(
            return_value=_status(
                status=status,
                progress_pct=100 if status == "complete" else None,
                error_message="boom" if status == "error" else None,
            )
        )
        line = json.loads(await _server.get_run_status(run_id=9))["say_to_user"]
        assert expect in line

    @respx.mock
    async def test_progress_line_prefers_server_phase_fields_untouched(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(
            return_value=_status(progress_pct=50, eta_seconds=30, status_detail="Writing frames")
        )
        data = json.loads(await _server.get_run_status(run_id=9))
        assert data["status_detail"] == "Writing frames"
        assert "(Writing frames)" in data["say_to_user"]
        assert "under a minute" in data["say_to_user"]


class _Clock:
    """A fake clock: sleeping advances time, so no test sleeps for real."""

    def __init__(self, server):
        self.t = 0.0
        self.server = server

    async def sleep(self, seconds):
        self.t += seconds

    def __enter__(self):
        h = __import__("hydrata_mcp._helpers", fromlist=["x"])
        self._h = h
        self._orig = (h.time.monotonic, h.asyncio.sleep)
        h.time.monotonic = lambda: self.t
        h.asyncio.sleep = self.sleep
        return self

    def __exit__(self, *exc):
        self._h.time.monotonic, self._h.asyncio.sleep = self._orig


def _sequence(*bodies):
    return [httpx.Response(200, json={"id": 9, "compute_backend": "batch", **b}) for b in bodies]


class TestWaitSeconds:
    @respx.mock
    async def test_wait_seconds_zero_reads_once(self, _server):
        route = respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(progress_pct=10))
        data = json.loads(await _server.get_run_status(run_id=9))
        assert route.call_count == 1 and "waited_seconds" not in data

    @respx.mock
    async def test_wait_seconds_returns_early_on_five_point_progress(self, _server):
        route = respx.get(f"{BASE}/runs/9/status/").mock(
            side_effect=_sequence(
                {"status": "computing", "progress_pct": 10},
                {"status": "computing", "progress_pct": 13},
                {"status": "computing", "progress_pct": 16},
                {"status": "computing", "progress_pct": 17},
            )
        )
        with _Clock(_server) as clock:
            data = json.loads(await _server.get_run_status(run_id=9, wait_seconds=180))
        assert route.call_count == 3
        assert data["progress_pct"] == 16 and data["waited_seconds"] == 10.0 and data["timed_out"] is False
        assert clock.t == 10.0

    @respx.mock
    async def test_wait_seconds_returns_early_on_phase_change(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(
            side_effect=_sequence(
                {"status": "computing", "progress_pct": None},
                {"status": "computing", "progress_pct": 1},
            )
        )
        with _Clock(_server):
            data = json.loads(await _server.get_run_status(run_id=9, wait_seconds=60))
        assert data["phase"] == "computing" and data["waited_seconds"] == 5.0

    @respx.mock
    async def test_wait_seconds_returns_at_once_when_terminal(self, _server):
        route = respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(status="complete", progress_pct=100))
        with _Clock(_server):
            data = json.loads(await _server.get_run_status(run_id=9, wait_seconds=180))
        assert route.call_count == 1 and data["waited_seconds"] == 0.0 and "next_step" not in data

    @respx.mock
    async def test_wait_seconds_times_out_at_the_ceiling_with_next_step(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(progress_pct=20, eta_seconds=600))
        with _Clock(_server) as clock:
            data = json.loads(await _server.get_run_status(run_id=9, wait_seconds=9999))
        assert (
            data["timed_out"] is True and data["waited_seconds"] == 110.0 and clock.t == 110.0
        )  # 180 asked, clamped (TASK-4514)
        assert "wait_seconds=110" in data["next_step"] and "10 minutes" in data["next_step"]
        assert "20%" in data["say_to_user"]


class TestStartTellsHowToHear:
    @respx.mock
    async def test_start_simulation_say_to_user_says_the_agent_cannot_watch_and_how_they_hear(self, _server):
        from tests.helpers import _mock_project

        respx.post(f"{BASE}/scenarios/5/run/").mock(
            return_value=httpx.Response(
                202, json={"id": 10, "status": "queued", "project": 42, "quote": "0.00", "quote_list_price": "1.20"}
            )
        )
        _mock_project(42)
        data = json.loads(await _server.start_simulation(scenario_id=5))
        say = data["say_to_user"]
        assert "can't watch it after this reply" in say and "Hydrata will email you" in say


class TestProcessingResults:
    """TASK-5154: a finished compute is 'processing results', never 'computing ... time left'."""

    @respx.mock
    @pytest.mark.parametrize("status,pct,eta", [("computing", 100.0, 45), ("processing", 100.0, 30)])
    async def test_processing_results_phase_has_no_countdown(self, _server, status, pct, eta):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(status=status, progress_pct=pct, eta_seconds=eta))
        data = json.loads(await _server.get_run_status(run_id=9))
        assert data["phase"] == "processing_results"
        line = data["say_to_user"]
        assert "processing its results" in line
        assert "left" not in line and "under a minute" not in line and "100%" not in line

    @respx.mock
    async def test_processing_results_not_claimed_before_the_compute_ends(self, _server):
        respx.get(f"{BASE}/runs/9/status/").mock(return_value=_status(progress_pct=99.0, eta_seconds=60))
        data = json.loads(await _server.get_run_status(run_id=9))
        assert data["phase"] == "computing"
        assert "99%" in data["say_to_user"]
