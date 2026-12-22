"""Rate/quota recovery uses a fake clock and never calls a real AI service."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from processing import provider


class ProviderLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"RUSLEX_AI_STATE_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        provider._deadlines.clear()
        self.clock = 1000.0
        self.sleeps = []

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.clock += seconds

        self.now = patch(
            "processing.provider.time.time", side_effect=lambda: self.clock
        )
        self.sleep = patch("processing.provider.time.sleep", side_effect=sleep)
        self.now.start()
        self.sleep.start()
        self.addCleanup(self.now.stop)
        self.addCleanup(self.sleep.stop)

    def fallback_env(self):
        return patch.dict(os.environ, {
            "RUSLEX_AI_PRIMARY_MODEL": "openai/primary",
            "RUSLEX_AI_FALLBACK_MODEL": "antigravity/fallback",
            "RUSLEX_AI_RECEIPTS_DIR": str(Path(self.temp.name) / "receipts"),
        })

    def test_quota_switches_to_fallback_then_recovers_primary_without_wait(self):
        with self.fallback_env(), patch(
            "processing.provider._opencode_once",
            side_effect=[provider.ProviderLimit(90), {"results": [{"id": 8}]}],
        ) as primary, patch("processing.provider._antigravity_once",
                           return_value={"results": [{"id": 7}]}) as fallback:
            self.assertEqual(provider.opencode("private prompt", "openai/primary", "opencode", 30),
                             {"results": [{"id": 7}]})
            self.assertEqual(provider.response_model("openai/primary", provider.opencode), "antigravity/fallback")
            self.assertEqual(provider.opencode("next", "openai/primary", "opencode", 30),
                             {"results": [{"id": 7}]})
            self.clock += 91
            self.assertEqual(provider.opencode("third", "openai/primary", "opencode", 30),
                             {"results": [{"id": 8}]})
        self.assertEqual(self.sleeps, [])
        self.assertEqual((primary.call_count, fallback.call_count), (2, 2))
        receipt = next((Path(self.temp.name) / "receipts").glob("*.jsonl"))
        rows = [json.loads(line) for line in receipt.read_text().splitlines()]
        self.assertEqual([r["actual_model"] for r in rows],
                         ["antigravity/fallback", "antigravity/fallback", "openai/primary"])
        self.assertNotIn("private prompt", receipt.read_text())
        self.assertEqual(rows[0]["result_ids"], [7])

    def test_both_providers_limited_waits_for_first_recovery(self):
        with self.fallback_env(), patch(
            "processing.provider._opencode_once", side_effect=provider.ProviderLimit(120)
        ), patch("processing.provider._antigravity_once",
                 side_effect=[provider.ProviderLimit(45), {"ok": True}]):
            self.assertEqual(provider.opencode("prompt", "openai/primary", "opencode", 30), {"ok": True})
        self.assertEqual(sum(self.sleeps), 45)

    def test_configuration_errors_never_switch_providers(self):
        with self.fallback_env(), patch(
            "processing.provider._opencode_once", side_effect=RuntimeError("bad credentials")
        ), patch("processing.provider._antigravity_once") as fallback:
            with self.assertRaisesRegex(RuntimeError, "bad credentials"):
                provider.opencode("prompt", "openai/primary", "opencode", 30)
            fallback.assert_not_called()

    def test_independent_verifier_disables_fallback_in_parallel(self):
        from processing.parallel import process_batches

        @provider.fixed_verifier
        def run(*, verify_model):
            result = []
            process_batches([1, 2], workers=2,
                            produce=lambda task: provider.models_for("openai/primary"),
                            save=lambda task, models: result.append(models))
            return result

        with self.fallback_env():
            self.assertEqual(run(verify_model="antigravity/fallback"),
                             [("openai/primary",), ("openai/primary",)])
            self.assertEqual(provider.models_for("openai/primary"),
                             ("openai/primary", "antigravity/fallback"))
            self.assertEqual(provider.models_for("openai/other"), ("openai/other",))

    def test_structured_retry_after_and_recovery_reuse_same_request(self):
        error = json.dumps(
            {
                "type": "error",
                "error": {
                    "statusCode": 429,
                    "message": "Rate limit exceeded",
                    "responseHeaders": {"Retry-After": "75"},
                },
            }
        )
        success = json.dumps({"type": "text", "part": {"text": '{"results":[]}'}})
        outputs = [
            SimpleNamespace(returncode=1, stdout=error, stderr=""),
            SimpleNamespace(returncode=0, stdout=success, stderr=""),
        ]
        with patch("processing.provider.subprocess.run", side_effect=outputs) as calls:
            result = provider.opencode("unchanged prompt", "test/model", "opencode", 30)
        self.assertEqual(result, {"results": []})
        self.assertEqual(sum(self.sleeps), 75)
        self.assertTrue(all(delay <= 30 for delay in self.sleeps))
        self.assertEqual(calls.call_args_list[0].args, calls.call_args_list[1].args)
        self.assertEqual(list(Path(self.temp.name).glob("*.json")), [])

    def test_zero_exit_error_events_and_daily_quota_wait(self):
        limited = json.dumps(
            {
                "type": "error",
                "error": {
                    "message": "Daily token limit exceeded. Try again in 2h 3m 4s"
                },
            }
        )
        recovered = json.dumps({"type": "text", "part": {"text": '{"ok":true}'}})
        with patch(
            "processing.provider.subprocess.run",
            side_effect=[
                SimpleNamespace(returncode=0, stdout=limited, stderr=""),
                SimpleNamespace(returncode=0, stdout=recovered, stderr=""),
            ],
        ):
            self.assertEqual(
                provider.opencode("prompt", "test/model", "opencode", 30), {"ok": True}
            )
        self.assertGreaterEqual(sum(self.sleeps), 7384)

    def test_quota_state_survives_process_restart_and_is_shared_by_models(self):
        provider._pause("test", 120)
        provider._deadlines.clear()  # Simulate another process using the saved cooldown.
        with patch(
            "processing.provider._opencode_once", return_value={"ok": True}
        ) as call:
            self.assertEqual(
                provider.opencode("prompt", "test/another-model", "opencode", 30),
                {"ok": True},
            )
        self.assertEqual(sum(self.sleeps), 120)
        self.assertEqual(call.call_count, 1)
        self.assertFalse(list(Path(self.temp.name).glob("*.json")))

    def test_new_limit_never_shortens_a_persisted_reset(self):
        provider._pause("test", 3600)
        provider._deadlines.clear()
        provider._pause("test", 30)
        self.assertEqual(provider._deadline("test"), 4600)

    def test_auth_and_context_errors_fail_without_waiting(self):
        for message in (
            "Invalid API key: 401",
            "Context length exceeded: maximum context 128000 tokens",
        ):
            with self.subTest(message=message), patch(
                "processing.provider.subprocess.run",
                return_value=SimpleNamespace(returncode=1, stdout="", stderr=message),
            ) as call:
                with self.assertRaises(RuntimeError):
                    provider.opencode("prompt", "test/model", "opencode", 30)
                self.assertEqual(call.call_count, 1)
        self.assertEqual(self.sleeps, [])

    def test_timeout_during_provider_retry_keeps_limit_information(self):
        first = subprocess.TimeoutExpired(
            "opencode", 30, output=b"", stderr=b"429 resource_exhausted; retry in 45s"
        )
        with patch(
            "processing.provider.subprocess.run",
            side_effect=[
                first,
                SimpleNamespace(returncode=0, stdout='{"ok":true}', stderr=""),
            ],
        ):
            self.assertEqual(
                provider.opencode("prompt", "test/model", "opencode", 30), {"ok": True}
            )
        self.assertEqual(sum(self.sleeps), 45)

    def test_nested_retry_metadata_and_token_rate_limits(self):
        problem = provider._error(
            {
                "statusCode": 429,
                "responseBody": json.dumps(
                    {
                        "error": {
                            "message": "Maximum tokens per minute rate limit exceeded",
                            "details": [{"retryDelay": "125s"}],
                        }
                    }
                ),
            }
        )
        self.assertIsInstance(problem, provider.ProviderLimit)
        self.assertEqual(problem.retry_after, 125)
        direct = json.dumps(
            {
                "error": {
                    "code": "RESOURCE_EXHAUSTED",
                    "message": "Quota exceeded",
                    "retry_after": 20,
                }
            }
        )
        with self.assertRaises(provider.ProviderLimit):
            provider.model_response(direct)

    def test_invalid_model_text_is_not_treated_as_a_provider_quota(self):
        output = json.dumps(
            {
                "type": "text",
                "part": {
                    "text": "The entry says quota exceeded, and this is invalid JSON"
                },
            }
        )
        with self.assertRaises(ValueError):
            provider.model_response(output)

    def test_truncated_json_is_retried_without_creating_quota_cooldowns(self):
        invalid = json.dumps(
            {
                "type": "text",
                "part": {
                    "text": '{"results":[{"id":3276,"relations":[{"target_lemma":"горючий","confidence":'
                },
            }
        )
        valid = json.dumps({"type": "text", "part": {"text": '{"results":[]}'}})
        with patch(
            "processing.provider.subprocess.run",
            side_effect=[
                SimpleNamespace(returncode=0, stdout=invalid, stderr=""),
                SimpleNamespace(returncode=0, stdout=valid, stderr=""),
            ],
        ) as calls:
            self.assertEqual(
                provider.opencode("original", "test/model", "opencode", 30),
                {"results": []},
            )
        self.assertEqual(calls.call_count, 2)
        self.assertIn("complete JSON", calls.call_args_list[1].args[0][-1])
        self.assertEqual(self.sleeps, [])
        self.assertEqual(list(Path(self.temp.name).glob("*.json")), [])

    def test_invalid_json_retries_are_bounded_and_do_not_log_model_payloads(self):
        invalid = json.dumps(
            {"type": "text", "part": {"text": "PRIVATE OUTPUT INCOMPLETE {"}}
        )
        with patch(
            "processing.provider.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=invalid, stderr=""),
        ) as calls:
            with self.assertRaises(provider.ModelResponseError) as error:
                provider.opencode("prompt", "test/model", "opencode", 30)
        self.assertEqual(calls.call_count, 3)
        self.assertNotIn("PRIVATE", str(error.exception))

    def test_oversized_unicode_prompt_reaches_real_child_process_intact(self):
        # More than Linux's usual per-argument limit, with Cyrillic/line breaks.
        prompt = "проверка ё\n" * 20000
        self.assertGreater(len(prompt.encode("utf-8")), 128 * 1024)
        fake = Path(self.temp.name) / "fake-opencode"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import hashlib, json, sys\n"
            "data = sys.stdin.buffer.read()\n"
            "print(json.dumps({'sha256': hashlib.sha256(data).hexdigest(), 'args': sys.argv[1:]}))\n",
            encoding="utf-8",
        )
        fake.chmod(0o700)
        answer = provider.opencode(prompt, "test/model", str(fake), 30)
        self.assertEqual(answer["sha256"], hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        self.assertEqual(answer["args"][-2:], ["--model", "test/model"])

    def test_unexpected_os_argument_limit_retries_with_stdin(self):
        # Even short arguments can hit the total argv/environment limit.
        prompt = "Сохранить полный текст"
        error = OSError(errno.E2BIG, "Argument list too long")
        with patch.object(provider.subprocess, "run", side_effect=[
            error, SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")
        ]) as calls:
            self.assertEqual(provider.opencode(prompt, "test/model", "opencode", 30), {"ok": True})
        first, second = calls.call_args_list
        self.assertEqual(first.args[0][-1], prompt)
        self.assertEqual(second.args[0], first.args[0][:-1])
        self.assertEqual(second.kwargs["input"], prompt)
        self.assertNotIn("stdin", second.kwargs)
        self.assertEqual(self.sleeps, [])

    def test_stdin_launch_failure_is_bounded(self):
        error = OSError(errno.E2BIG, "Argument list too long")
        with patch.object(provider.subprocess, "run", side_effect=error) as calls:
            with self.assertRaisesRegex(RuntimeError, "even without a prompt argument"):
                provider.opencode("p", "test/model", "opencode", 30)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(self.sleeps, [])

    def test_user_interrupt_can_stop_a_quota_wait(self):
        provider._pause("test", 3600)
        with patch(
            "processing.provider.time.sleep", side_effect=KeyboardInterrupt
        ), patch("processing.provider._opencode_once") as call:
            with self.assertRaises(KeyboardInterrupt):
                provider.opencode("prompt", "test/model", "opencode", 30)
        call.assert_not_called()
        self.assertTrue(list(Path(self.temp.name).glob("*.json")))


if __name__ == "__main__":
    unittest.main()
