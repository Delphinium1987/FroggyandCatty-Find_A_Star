import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import review
import sol_traffic
import store


class SolTrafficTests(unittest.TestCase):
    def test_only_subprocess_stdio_helpers_are_disabled(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config.toml"
            content = ('[mcp_servers.local-renderer]\ncommand="renderer"\n'
                       '[mcp_servers.remote]\nurl="http://localhost:1234"\n')
            config.write_text(content, encoding="utf-8")
            review._image_only_overrides.cache_clear()
            try:
                with patch.dict(os.environ, {"CODEX_HOME": folder}), patch.object(store, "ROOT", root):
                    self.assertEqual(review._image_only_overrides(), ["-c", "mcp_servers.local-renderer.enabled=false"])
                self.assertEqual(config.read_text(encoding="utf-8"), content)
            finally:
                review._image_only_overrides.cache_clear()

    def test_retry_after_and_shared_cooldown(self):
        clock = [100.0]
        starts, attempts = [], []
        pool = sol_traffic.Traffic(8)

        def send(meta):
            starts.append(clock[0])
            if len(starts) == 1:
                meta["rate_limit_signals"] = 1
                raise sol_traffic.RateLimited("HTTP 429", delay=17.5)
            return "complete"

        with (
            patch("sol_traffic.time.monotonic", side_effect=lambda: clock[0]),
            patch(
                "sol_traffic.time.sleep", side_effect=lambda d: clock.__setitem__(0, clock[0] + d)
            ),
        ):
            self.assertEqual(pool.run(send, on_attempt=attempts.append), "complete")
        self.assertEqual(starts, [100.0, 117.5])
        self.assertEqual([a["status"] for a in attempts], ["rate_limited", "ok"])
        self.assertEqual(
            (pool.active, pool.retries, pool.limits, pool.cli_limit_signals), (0, 1, 1, 1)
        )

    def test_hard_quota_fails_without_retry(self):
        traffic = sol_traffic.Traffic(20)

        def denied(meta):
            raise RuntimeError("429 insufficient_quota")

        with self.assertRaisesRegex(RuntimeError, "insufficient_quota"):
            traffic.run(denied)
        with self.assertRaisesRegex(RuntimeError, "insufficient_quota"):
            traffic.run(lambda _: self.fail("Dispatched new work after a terminal provider error"))
        self.assertEqual(
            (traffic.attempts, traffic.retries, traffic.limits, traffic.active), (1, 0, 0, 0)
        )
        for n in (0, 21, True):
            with self.assertRaises(ValueError):
                sol_traffic.Traffic(n)

    def test_cli_rate_limit_in_failed_turn_is_preserved(self):
        event = {
            "type": "turn.failed",
            "error": {"message": "Too many requests", "retry_after_ms": 12500},
        }
        rc = subprocess.CompletedProcess([], 1, json.dumps(event), "")
        with (
            patch("review.shutil.which", return_value="codex.exe"),
            patch("review.subprocess.run", return_value=rc),
        ):
            trace = {}
            with self.assertRaises(sol_traffic.RateLimited) as caught:
                review.invoke_images(["a.png"], "test", "schema.json", telemetry=trace)
        self.assertEqual(caught.exception.delay, 12.5)
        self.assertEqual(trace["rate_limit_signals"], 1)
        self.assertEqual(sol_traffic.retry_after("please try again in 250ms"), 0.25)
        self.assertEqual(sol_traffic.retry_after("Retry-After: 18"), 18)
        self.assertEqual(sol_traffic.retry_after("Please try again in 1m15.5s"), 75.5)
        self.assertEqual(sol_traffic.retry_after("", {"Retry-After": "9"}), 9)
        with patch("sol_traffic.time.time", return_value=0):
            self.assertEqual(
                sol_traffic.retry_after("Retry-After: Thu, 01 Jan 1970 00:01:30 GMT"), 90
            )

    def test_success_with_cli_internal_limit_indication(self):
        events = [
            {"type": "error", "message": "Reconnecting: HTTP 429"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
            {
                "type": "turn.completed",
                "usage": {"output_tokens": 28, "reasoning_output_tokens": 10},
            },
        ]
        rc = subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, events)), "")
        with (
            patch("review.shutil.which", return_value="codex.exe"),
            patch("review.subprocess.run", return_value=rc),
        ):
            trace = {}
            self.assertEqual(
                review.invoke_images(["a.png"], "test", "schema.json", telemetry=trace), {}
            )
        self.assertEqual(trace["rate_limit_signals"], 1)
        self.assertEqual(trace["usage"]["output_tokens"], 28)
