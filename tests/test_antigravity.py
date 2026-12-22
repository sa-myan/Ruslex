"""Exercise the optional provider without contacting either model service."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from processing import antigravity, provider


MODEL = "antigravity/gemini-4-hydrogen-medium"


def result(response='{"results":[]}', *, status="SUCCESS", error=None, code=0):
    return subprocess.CompletedProcess([], code, json.dumps({
        "status": status, "response": response, "error": error,
    }), "")


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "google"
        self.cooldowns = Path(self.temp.name) / "cooldowns"
        self.env = patch.dict(os.environ, {
            "RUSLEX_ANTIGRAVITY_HOME": str(self.home),
            "RUSLEX_AI_STATE_DIR": str(self.cooldowns),
            "GEMINI_API_KEY": "unused-fixture-key",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        provider._deadlines.clear()
        self.addCleanup(provider._deadlines.clear)

    def test_model_routing_preserves_openai_and_uses_isolated_google_profile(self):
        def agy(args, **kwargs):
            self.assertEqual(args[0], str(self.home / ".local/bin/agy"))
            self.assertEqual(args[args.index("--model") + 1], MODEL.split("/", 1)[1])
            self.assertEqual(args[args.index("--print") + 1], "fixture prompt")
            self.assertEqual(args[args.index("--output-format") + 1], "json")
            self.assertEqual(args[args.index("--print-timeout") + 1], "30s")
            self.assertNotIn("--dangerously-skip-permissions", args)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs["env"]["HOME"], str(self.home))
            self.assertNotIn("GEMINI_API_KEY", kwargs["env"])
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
            settings = self.home / ".gemini/antigravity-cli/settings.json"
            cfg = json.loads(settings.read_text())
            self.assertEqual(cfg["agentMode"], "")
            self.assertEqual(cfg["permissions"]["allow"], [])
            self.assertEqual(cfg["permissions"]["deny"], antigravity.DENY)
            return result()
        with patch.object(provider.subprocess, "run", side_effect=agy), patch.object(
            provider, "_opencode_once", return_value={"openai": True}
        ) as openai:
            self.assertEqual(provider.opencode("fixture prompt", MODEL, "opencode", 30),
                             {"results": []})
            openai.assert_not_called()
            self.assertEqual(provider.opencode("p", "openai/gpt-6.2-sol", "opencode", 30),
                             {"openai": True})
            openai.assert_called_once_with("p", "openai/gpt-6.2-sol", "opencode", 30)

    def test_large_prompt_streams_one_turn_and_reads_only_final_result(self):
        prompt = "словообразование ё\n" * 12000
        def agy(args, **kwargs):
            self.assertNotIn("--print", args)
            self.assertEqual(args[args.index("--model") + 1], MODEL.split("/", 1)[1])
            self.assertEqual(args[args.index("--input-format") + 1], "stream-json")
            self.assertEqual(args[args.index("--output-format") + 1], "stream-json")
            self.assertEqual(json.loads(kwargs["input"]),
                             {"event": "user", "message": {"content": prompt}})
            stream = "\n".join(json.dumps(event) for event in [
                {"event": "step_update", "step_update": {"text_delta": "not the answer"}},
                {"event": "result", "result": {"status": "SUCCESS", "response": '{"ok": true}'}}
            ])
            return subprocess.CompletedProcess(args, 0, stream, "")
        with patch.object(provider.subprocess, "run", side_effect=agy) as calls:
            self.assertEqual(provider.opencode(prompt, MODEL, "opencode", 30), {"ok": True})
        self.assertEqual(calls.call_count, 1)

    def test_settings_preserve_preferences_but_replace_unsafe_permissions(self):
        settings = self.home / ".gemini/antigravity-cli/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({
            "colorScheme": "dark", "agentMode": "auto",
            "permissions": {"allow": ["command(*)"], "deny": []},
        }))
        antigravity.prepare()
        cfg = json.loads(settings.read_text())
        self.assertEqual(cfg["colorScheme"], "dark")
        self.assertEqual(cfg["agentMode"], "")
        self.assertEqual(cfg["permissions"]["allow"], [])
        self.assertEqual(cfg["permissions"]["deny"], antigravity.DENY)

    def test_success_envelope_and_invalid_model_json_retry(self):
        with patch.object(provider.subprocess, "run", side_effect=[
            result("quota exceeded is an incomplete model answer"),
            result(' ```json\n{"results":[]}\n``` '),
        ]) as calls:
            self.assertEqual(provider.opencode("p", MODEL, "opencode", 30), {"results": []})
        self.assertIn("previous response was incomplete", calls.call_args.args[0][2])
        self.assertEqual(list(self.cooldowns.glob("*.json")), [])

    def test_model_json_retries_are_bounded(self):
        with patch.object(provider.subprocess, "run", return_value=result("PRIVATE {")) as calls:
            with self.assertRaises(provider.ModelResponseError) as caught:
                provider.opencode("p", MODEL, "opencode", 30)
        self.assertEqual(calls.call_count, 3)
        self.assertNotIn("PRIVATE", str(caught.exception))

    def test_provider_error_envelope_uses_separate_persisted_cooldown(self):
        clock = [1000.0]
        def wait(seconds):
            # Google is cooling down, not OpenAI.
            self.assertGreater(provider.cooldown_deadline(MODEL), clock[0])
            self.assertEqual(provider.cooldown_deadline("openai/gpt-6.2-sol"), 0)
            clock[0] += seconds
        with patch.object(provider.time, "time", side_effect=lambda: clock[0]), patch.object(
            provider.time, "sleep", side_effect=wait
        ), patch.object(provider.subprocess, "run", side_effect=[
            result(status="ERROR", error={"code": "RESOURCE_EXHAUSTED", "retryDelay": "75s"}),
            result(),
        ]):
            self.assertEqual(provider.opencode("p", MODEL, "opencode", 30), {"results": []})
        self.assertEqual(clock[0], 1075.0)
        self.assertEqual(list(self.cooldowns.glob("*.json")), [])

    def test_auth_context_and_missing_cli_fail_without_retry(self):
        for failure, expected in (
            (result(status="ERROR", error="Unauthorized: log in", code=1), RuntimeError),
            (result(status="ERROR", error="Context length exceeded", code=1), provider.ContextLimit),
            (FileNotFoundError(), RuntimeError),
        ):
            with self.subTest(failure=failure), patch.object(
                provider.subprocess, "run", side_effect=[failure]
            ) as calls:
                with self.assertRaises(expected):
                    provider.opencode("p", MODEL, "opencode", 30)
                self.assertEqual(calls.call_count, 1)

    def test_timeout_retains_rate_limit_metadata(self):
        failure = subprocess.TimeoutExpired("agy", 35, stderr=b"429; retry after 25s")
        with patch.object(provider.subprocess, "run", side_effect=failure):
            with self.assertRaises(provider.ProviderLimit) as caught:
                provider._antigravity_once("p", MODEL, 30)
        self.assertEqual(caught.exception.retry_after, 25)

    def test_install_uses_official_installer_and_private_disk(self):
        executable = self.home / ".local/bin/agy"
        def install(args, **kwargs):
            self.assertEqual(kwargs["env"]["HOME"], str(self.home))
            self.assertTrue(Path(kwargs["env"]["TMPDIR"]).is_relative_to(self.home))
            if args[0] == "bash":
                executable.parent.mkdir(parents=True)
                executable.touch()
        with patch("sys.argv", ["antigravity", "install"]), patch.object(
            antigravity.subprocess, "run", side_effect=install
        ) as commands, patch.object(antigravity.subprocess, "call", return_value=0) as check:
            self.assertEqual(antigravity.main(), 0)
        self.assertEqual(commands.call_args_list[0].args[0][:3],
                         ["curl", "-fsSL", antigravity.INSTALLER])
        self.assertEqual(commands.call_args_list[1].args[0][0], "bash")
        self.assertEqual(check.call_args.args[0], [str(executable), "--version"])

    def test_invalid_model_slug_does_not_call_cli(self):
        with patch.object(provider.subprocess, "run") as calls:
            for model in ("antigravity", "antigravity/", "antigravity/--mode"):
                with self.assertRaises(ValueError):
                    provider.opencode("p", model, "opencode", 30)
        calls.assert_not_called()

    def test_setup_login_uses_same_home_and_no_browser(self):
        executable = self.home / ".local/bin/agy"
        executable.parent.mkdir(parents=True)
        executable.touch()
        with patch("sys.argv", ["antigravity", "auth"]), patch.object(
            antigravity.subprocess, "call", return_value=0
        ) as call:
            self.assertEqual(antigravity.main(), 0)
        self.assertEqual(call.call_args.args[0], [str(executable), "login", "--no-browser"])
        self.assertEqual(call.call_args.kwargs["env"]["HOME"], str(self.home))


if __name__ == "__main__":
    unittest.main()
