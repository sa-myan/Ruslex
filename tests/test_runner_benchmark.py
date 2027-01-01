import json
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from processing import opencode_runtime as oc, provider, runner_benchmark as bench
from scripts import runner_benchmark as host


class RunnerTests(unittest.TestCase):
    def test_isolated_defaults_and_image(self):
        with oc.request("opencode") as (work, _, args):
            self.assertEqual(args, ["opencode", "--standalone", "run"])
        self.assertFalse(work.exists())
        with oc.runtime("server") as client, oc.request("opencode", image=True) as (
            _,
            _,
            args,
        ):
            self.assertIn("--standalone", args)
            self.assertIsNone(client.server)
        with self.assertRaises(ValueError), oc.runtime("codex"):
            pass

    def test_job_local_lifecycle_and_timeout(self):
        with TemporaryDirectory() as d:
            cli = Path(d) / "fake"
            cli.write_text("""#!/usr/bin/env python3
import sys, time
assert sys.argv[1:] == ['serve','--hostname','127.0.0.1','--port','0']
print('server listening on http://127.0.0.1:1234', flush=True)
time.sleep(60)
""")
            cli.chmod(0o700)
            with oc.runtime("server") as client:
                with oc.request(str(cli)) as (work, env, prefix):
                    self.assertIn("--title", prefix)
                    self.assertIn("http://127.0.0.1:1234", prefix)
                    self.assertNotIn("--session", prefix)
                    self.assertTrue(env["OPENCODE_PASSWORD"])
                    config = json.loads((work / "opencode.json").read_text())
                    self.assertEqual(config["policies"][0]["effect"], "deny")
                proc = client.server
                with oc.request(str(cli)) as (other, _, _):
                    self.assertEqual(work, other)
                    self.assertIs(proc, client.server)
                with patch.object(
                    provider, "_run_prompt", side_effect=TimeoutExpired("cli", 1)
                ):
                    with self.assertRaisesRegex(RuntimeError, "timed out"):
                        provider._opencode_once("sample", "bench/sample", str(cli), 1)
                self.assertIsNotNone(proc.poll())
                with self.assertRaisesRegex(RuntimeError, "stopped"), oc.request(
                    str(cli)
                ):
                    pass
            self.assertFalse(work.exists())

    def test_no_shared_sessions_or_tools(self):
        sessions = bench.Sessions()
        sessions.check('{"sessionID":"x"}')
        for event in [
            '{"sessionID":"x"}',
            "{}",
            '{"type":"tool_use","sessionID":"y"}',
            '{"thread_id":"a"}\n{"thread_id":"b"}',
        ]:
            with self.assertRaises(ValueError):
                sessions.check(event)

    def test_live_probes_require_separate_home(self):
        def respond(prompt, model, exe, timeout):
            i = int(prompt.split()[2].rstrip("."))
            with oc.request(exe) as (work, env, _):
                self.assertEqual(model, "openai/gpt-6.3-astra")
                self.assertEqual(env["HOME"], "/state")
                self.assertNotIn(
                    "providers", json.loads((work / "opencode.json").read_text())
                )
                oc.observe(json.dumps(dict(sessionID=str(i))))
            return bench.fixture(i)[1]

        with patch.object(provider, "_opencode_once", respond):
            row = bench.measure("titled", 4, 2, None, [])
        self.assertEqual(row["sessions"], 5)
        self.assertIsNone(row["local_requests"])
        with self.assertRaises(ValueError):
            bench.measure("codex", 1, 1, None, [])

    def test_no_mutable_data_mounts(self):
        args = SimpleNamespace(
            workers=2, samples=4, codex=True, tune=False, live=False, login=False
        )
        with TemporaryDirectory() as d:
            folder = Path(d)
            cmd = host.docker_command(args, "image", folder)
            self.assertIn("--network=none", cmd)
            self.assertIn("--read-only", cmd)
            self.assertEqual(cmd.count("-v"), 2)
            self.assertTrue(
                all(cmd[i + 1].endswith(":ro") for i, x in enumerate(cmd) if x == "-v")
            )
            self.assertNotIn(str(folder), " ".join(cmd))
            args.live, args.codex = True, False
            cmd = host.docker_command(args, "image", folder)
            self.assertIn(f"{folder}/isolated-login:/state", cmd)
            self.assertIn("--live", cmd)
            self.assertNotIn("--codex", cmd)

    @patch.object(host.time, "sleep")
    @patch.object(host.subprocess, "run")
    def test_queue_waits_for_idle(self, run, sleep):
        busy = SimpleNamespace(stdout="running")
        run.side_effect = [busy, busy, SimpleNamespace(stdout="")]
        with self.assertRaises(ValueError):
            host.wait_for_idle(False)
        host.wait_for_idle(True)
        sleep.assert_called_once_with(30)
        self.assertIn(
            "label=com.docker.compose.project=ruslex-processing", run.call_args[0][0]
        )

    def test_host_status_and_results_are_separate_from_saved_work(self):
        import os

        with TemporaryDirectory() as d:
            root = Path(d)
            (root / ".env").write_text("PUID=1000\n")
            work = root / "processing"
            work.mkdir()
            (work / "prior.json").write_text("unchanged")
            cli = root / "docker"
            cli.write_text("""#!/bin/sh
case "$1" in
ps) exit 0;;
run)
echo 'Testing standalone'
echo '{"mode":"standalone","median_s":2,"warm_per_min":30,"total_child_cpu_s":1}'
;;
*) exit 1;;
esac
""")
            cli.chmod(0o700)
            args = SimpleNamespace(
                workers=1,
                samples=1,
                codex=False,
                tune=False,
                live=False,
                login=False,
                wait=True,
            )
            with patch.object(host, "ROOT", root), patch.object(
                host, "data_root", return_value=root
            ), patch.object(host.os, "getuid", return_value=1000), patch.dict(
                os.environ, PATH=d
            ):
                host.run(args)
            self.assertEqual((work / "prior.json").read_text(), "unchanged")
            (result,) = (work / "benchmarks").glob("*.jsonl")
            self.assertEqual(json.loads(result.read_text())["warm_per_min"], 30)
            status = json.loads((work / "status" / (result.stem + ".json")).read_text())
            self.assertEqual(status["state"], "completed")
            self.assertIn("requests/min", status["events"][-1]["message"])


class TuningTests(unittest.TestCase):
    def rows(self):
        from processing import worker_tuning as tune

        return [
            dict(
                round=i // 3 + 1,
                workers=w,
                valid=6,
                wall_s={1: 24, 2: 13, 3: 12}[w],
                peak_mib=500,
                swap_growth_mib=0,
            )
            for i, w in enumerate(tune.ORDER)
        ]

    def test_selection_penalizes_pressure_invalid_results_and_noise(self):
        from processing.worker_tuning import recommend

        rows = self.rows()
        self.assertEqual(recommend(rows)["workers"], 2)
        rows[2]["wall_s"] = 7
        self.assertEqual(recommend(rows)["workers"], 3)
        rows[2]["swap_growth_mib"] = 20
        self.assertEqual(recommend(rows)["workers"], 2)
        rows[4]["valid"] = 4
        self.assertEqual(recommend(rows)["workers"], 1)
        rows[5]["peak_mib"] = 1030
        self.assertIsNone(recommend(rows)["workers"])
        with self.assertRaises(ValueError):
            recommend(rows[:-1])

    def test_live_tuning_mounts_only_benchmark_login_and_source(self):
        args = SimpleNamespace(
            workers=1, samples=5, tune=True, login=False, live=False, codex=False
        )
        with TemporaryDirectory() as root:
            cmd = host.docker_command(args, "image", Path(root))
            self.assertIn("--tune", cmd)
            self.assertNotIn("--network=none", cmd)
            mounts = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-v"]
            self.assertEqual(
                [m for m in mounts if not m.endswith(":ro")],
                [f"{root}/isolated-login:/state"],
            )

    def test_real_scheduler_with_fixture_responses(self):
        from processing import worker_tuning as tune
        from contextlib import redirect_stdout
        from io import StringIO
        from itertools import count

        session_ids = count()
        sessions = bench.Sessions()
        answers = {
            data["lemma"]: data["proposal"]
            for _, data in tune.tasks(True)
            if "proposal" in data
        }

        def reply(prompt, model, exe, timeout):
            self.assertEqual(model, tune.MODEL)
            oc.observe(json.dumps({"sessionID": str(next(session_ids))}))
            if prompt.startswith(tune.corpus.DRAFT):
                return answers[json.loads(prompt[len(tune.corpus.DRAFT) :])["lemma"]]
            if prompt.startswith(tune.corpus.VERIFY):
                return {
                    "confidence": "high",
                    "accept": False,
                    "reason": "Missing another sense.",
                }
            return {"ready": True}

        out = StringIO()
        with patch.object(
            provider, "_opencode_once", side_effect=reply
        ), redirect_stdout(out):
            report = tune.run({}, sessions, bench.container_memory)
        self.assertEqual(len(sessions.seen), 37)
        self.assertEqual(set(report["valid_per_min"]), {1, 2, 3})
        rows = [
            json.loads(line)
            for line in out.getvalue().splitlines()
            if line.startswith("{")
        ]
        self.assertEqual([row["workers"] for row in rows], [1, 2, 3, 3, 2, 1])
        self.assertEqual([row["valid"] for row in rows], [6] * 6)
        out = StringIO()
        sessions = bench.Sessions()
        with patch.object(
            provider, "_opencode_once", side_effect=reply
        ), redirect_stdout(out):
            result = tune.run({}, sessions, bench.container_memory, wide=True)
        self.assertEqual(len(sessions.seen), 145)
        self.assertEqual(set(result["measured_per_min"]), set(range(1, 7)))
        self.assertEqual(result["relative_to_three"][3], 1.0)
        self.assertEqual(out.getvalue().count('"valid": 12'), 12)
        with patch.object(
            provider, "_opencode_once", side_effect=provider.ProviderLimit()
        ), redirect_stdout(out), self.assertRaises(provider.ProviderLimit):
            tune.run({}, bench.Sessions(), bench.container_memory)

    def test_wide_comparison_uses_measured_baseline_and_checks_pressure(self):
        from processing import worker_tuning as tune

        rows = [
            dict(
                workers=n,
                round=i // 6 + 1,
                valid=12,
                count=12,
                wall_s=60 / n,
                cpu_pct=83,
                peak_mib=410,
                swap_growth_mib=0,
            )
            for i, n in enumerate(tune.WIDE_ORDER)
        ]
        result = tune.recommend(rows, wide=True)
        self.assertEqual(result["workers"], 6)
        self.assertEqual(result["relative_to_three"][6], 2)
        rows[5]["cpu_pct"] = 98
        rows[6]["cpu_pct"] = 96
        report = tune.recommend(rows, wide=True)
        self.assertEqual(report["workers"], 5)
        self.assertEqual(report["fastest"], 6)
        with patch("builtins.print") as printed:
            host.report_tuning(json.loads(json.dumps(report)))
        self.assertIn("CPU at least 95%", str(printed.call_args_list))
        self.assertIn("--workers 5", str(printed.call_args_list))
        rows[4]["valid"] = 9
        self.assertEqual(tune.recommend(rows, wide=True)["workers"], 4)
        rows[8]["swap_growth_mib"] = 30
        self.assertEqual(tune.recommend(rows, wide=True)["workers"], 3)
        with self.assertRaises(ValueError):
            tune.recommend(rows[:-1], wide=True)

    def test_twelve_real_request_slots_only_for_extended_server_batch(self):
        import os
        from threading import Barrier
        from processing.parallel import process_batches
        from processing.learner_senses import main
        import sys

        def work(i):
            with provider.request_slot():
                barrier.wait(timeout=5)
                return i

        with TemporaryDirectory() as d:
            for root in ("", d):
                with patch.dict(os.environ, RUSLEX_AI_STATE_DIR=root), oc.runtime(
                    "server"
                ):
                    barrier = Barrier(12)
                    done = []
                    process_batches(
                        range(12),
                        workers=12,
                        produce=work,
                        save=lambda _, result: done.append(result),
                    )
                    self.assertEqual(sorted(done), list(range(12)))
                    with self.assertRaises(ValueError):
                        process_batches(
                            [], workers=13, produce=work, save=lambda *args: None
                        )
            with patch.object(
                sys,
                "argv",
                ["learner_senses", "full", "--strategy", "corpus", "--workers", "12"],
            ), oc.runtime("server"), patch(
                "processing.learner_senses.execute"
            ) as execute:
                main()
                self.assertEqual(execute.call_args.args[0].workers, 12)
            self.assertEqual(provider.worker_limit(), 3)

    def test_cpu_measurement(self):
        from time import sleep

        with patch.object(
            bench, "cpu_seconds", side_effect=[1.0, 1.001]
        ), bench.container_memory() as metrics:
            sleep(0.01)
        self.assertGreater(metrics["cpu_pct"], 0)

    def test_wide_launcher(self):
        args = SimpleNamespace(
            workers=1, samples=5, tune="wide", login=False, live=False, codex=False
        )
        with TemporaryDirectory() as d:
            cmd = host.docker_command(args, "image", Path(d))
            self.assertIn("--tune-wide", cmd)
            self.assertNotIn("--tune", cmd)
            self.assertNotIn("--network=none", cmd)
            self.assertIn(f"{d}/isolated-login:/state", cmd)


class HighWorkerTests(unittest.TestCase):
    @staticmethod
    def records(high):
        from processing import worker_tuning as t

        order = t.HIGH_ORDER if high else t.WIDE_ORDER
        n = 36 if high else 12
        rows = [
            dict(
                mode="tune",
                model=t.MODEL,
                workers=w,
                round=i // 6 + 1,
                count=n,
                valid=n,
                median_s=5,
                wall_s=60 * n / (7 * w),
                peak_mib=500,
                cpu_pct=40,
                swap_growth_mib=0,
            )
            for i, w in enumerate(order)
        ]
        result = t.recommend(rows, wide=not high, baseline_six=42 if high else None)
        return rows + [result]

    def test_only_seven_to_twelve_new_trials(self):
        from processing import worker_tuning as t
        from contextlib import redirect_stdout
        from io import StringIO
        from itertools import count

        sessions = bench.Sessions()
        seq = count()

        def emit(*args):
            oc.observe(json.dumps({"sessionID": str(next(seq))}))
            return True, 1

        def warmup(*args):
            emit()
            return {"ready": True}

        stream = StringIO()
        with redirect_stdout(stream), patch.object(
            t, "call", side_effect=emit
        ), patch.object(provider, "_opencode_once", side_effect=warmup):
            t.run({}, sessions, bench.container_memory, baseline_six=42.26)
        rows = [
            json.loads(line)
            for line in stream.getvalue().splitlines()
            if line.startswith("{")
        ]
        self.assertEqual(
            [r["workers"] for r in rows], [7, 8, 9, 10, 11, 12, 12, 11, 10, 9, 8, 7]
        )
        self.assertEqual([r["count"] for r in rows], [36] * 12)
        self.assertEqual(len(sessions.seen), 433)
        self.assertTrue(all("p95_s" in r and "slowest_s" in r for r in rows))

    def test_historical_fallback_and_pressure(self):
        from processing.worker_tuning import recommend

        rows = self.records(True)[:-1]
        self.assertEqual(recommend(rows, baseline_six=42)["workers"], 11)
        self.assertEqual(recommend(rows, baseline_six=80)["workers"], 6)
        rows[4]["peak_mib"] = 768
        rows[5]["cpu_pct"] = rows[6]["cpu_pct"] = 98
        self.assertEqual(recommend(rows, baseline_six=42)["workers"], 9)
        for row in rows:
            row["swap_growth_mib"] = 22
        self.assertIsNone(recommend(rows, baseline_six=42)["workers"])
        with self.assertRaises(ValueError):
            recommend(rows[:-1], baseline_six=42)

    def test_ignore_incomplete_or_mismatched_reports(self):
        with TemporaryDirectory() as d:
            folder = Path(d)
            wide = self.records(False)

            def write(name, rows):
                (folder / name).write_text(
                    "".join(json.dumps(row) + "\n" for row in rows)
                )

            write("f.jsonl", wide[:-1])
            write("e.jsonl", self.records(True))
            write("d.jsonl", wide[:-1] + [dict(wide[-1], model="other")])
            with self.assertRaises(ValueError):
                host.six_baseline(folder)
            write("a.jsonl", wide)
            self.assertEqual(host.six_baseline(folder), ("a.jsonl", 42.0))

    def test_verified_handoff_preserves_pilot_and_checkpoints(self):
        from processing import learner_senses as learner
        import os

        with TemporaryDirectory() as d:
            root = Path(d)
            (root / ".env").write_text("PUID=1000\n")
            work = root / "processing"
            folder = work / "benchmarks"
            folder.mkdir(parents=True)
            prior = folder / "old.jsonl"
            prior.write_text("".join(json.dumps(r) + "\n" for r in self.records(False)))
            pilot = dict(
                mode="pilot",
                model=learner.DEFAULT,
                version=learner.VERSION,
                strategy="corpus",
                rows=[{"id": 1}],
                ready=1,
            )
            pilot["revision"] = learner.revision_of(pilot)
            path = work / "status" / "learner" / "pilot.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(pilot))
            with self.assertRaisesRegex(ValueError, "checkpoints"):
                host.check_resume(work, pilot["revision"])
            checkpoint = work / "audits" / "learner" / "answers" / "corpus" / "a.json"
            checkpoint.parent.mkdir(parents=True)
            checkpoint.write_text('{"protected":true}')
            with self.assertRaises(ValueError):
                host.check_resume(work, "f" * 64)
            cli = root / "docker"
            cli.write_text(
                '#!/bin/sh\nif [ "$1" = ps ]; then exit 0; fi\n'
                + "".join("echo '" + json.dumps(r) + "'\n" for r in self.records(True))
            )
            cli.chmod(0o700)
            args = SimpleNamespace(
                workers=1,
                samples=5,
                tune="high",
                wait=False,
                login=False,
                live=False,
                codex=False,
                resume_rebuild=pilot["revision"][:12],
            )
            with patch.object(host, "ROOT", root), patch.object(
                host, "data_root", return_value=root
            ), patch.object(host.os, "getuid", return_value=1000), patch.dict(
                os.environ, PATH=d
            ), patch.object(
                host.os, "execve"
            ) as launch, patch.object(
                host.os, "chdir"
            ), patch(
                "builtins.print"
            ):
                host.run(args)
                cmd = launch.call_args.args[1]
                self.assertEqual(
                    cmd,
                    [
                        "./process.sh",
                        "senses",
                        "full",
                        "--strategy",
                        "corpus",
                        "--model",
                        learner.DEFAULT,
                        "--approve",
                        pilot["revision"],
                        "--workers",
                        "11",
                    ],
                )
                self.assertEqual(
                    launch.call_args.args[2]["RUSLEX_OPENCODE_MODE"], "server"
                )
                launch.reset_mock()
                cli.write_text('#!/bin/sh\nif [ "$1" = ps ]; then exit 0; fi\nexit 1\n')
                with self.assertRaises(RuntimeError):
                    host.run(args)
                launch.assert_not_called()
            self.assertEqual(json.loads(path.read_text()), pilot)
            self.assertEqual(checkpoint.read_text(), '{"protected":true}')
