"""Regression checks for safe, VPS-local processing-state setup (no Docker needed)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]


class ProcessingLauncherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        for part in ("scripts", "lexicon_core"):
            shutil.copytree(PROJECT / part, self.project / part, ignore=shutil.ignore_patterns("__pycache__"))
        (self.project / "process.sh").write_bytes((PROJECT / "process.sh").read_bytes())
        (self.project / "process.sh").chmod(0o755)
        self.data = self.root / "data"
        self.uid = "1234"
        (self.project / ".env").write_text(
            f"DATA_ROOT={self.data}\nPUID={self.uid}\nPGID=1234\n"
        )
        binary = self.root / "bin"
        binary.mkdir()
        fake_docker = binary / "docker"
        fake_docker.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> "$MOCK_DOCKER_LOG"\n'
            'case " $* " in\n'
            '  *" state-init "*)\n'
            '    mkdir -p "$MOCK_DATA_ROOT/processing/state"\n'
            '    touch "$MOCK_DATA_ROOT/processing/state/.ruslex-ready-$MOCK_UID"\n'
            '    ;;\n'
            'esac\n'
        )
        fake_docker.chmod(0o755)
        self.log = self.root / "docker.log"
        self.env = os.environ.copy()
        self.env.update(
            PATH=f"{binary}:{os.environ.get('PATH', '')}",
            MOCK_DOCKER_LOG=str(self.log),
            MOCK_DATA_ROOT=str(self.data),
            MOCK_UID=self.uid,
        )

    def run_command(self, *args):
        return subprocess.run(
            ["sh", "./process.sh", *args],
            cwd=self.project,
            env=self.env,
            text=True,
            capture_output=True,
        )

    def log_lines(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_sense_comparisons_use_read_only_containers_and_follow_future_books(self):
        self.assertEqual(self.run_command("senses", "compare").returncode, 0)
        self.assertIn(
            "worker python -m processing.learner_senses compare", self.log_lines()[-1]
        )
        self.assertEqual(self.run_command("senses", "pilot").returncode, 0)
        self.assertIn(
            "worker python -m processing.learner_senses pilot", self.log_lines()[-1]
        )
        self.assertEqual(
            self.run_command("senses", "publish", "--confirm", "a" * 12).returncode, 0
        )
        self.assertIn(
            "rehearsal python -m processing.learner_senses publish",
            self.log_lines()[-1],
        )
        marker = self.data / "processing" / "status" / "learner" / "active.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("{}")
        result = self.run_command(
            "book-finish", "test_book", "--confirm", "--workers", "1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "worker python -m processing.learner_senses refresh --workers 1",
            self.log_lines()[-1],
        )

    def test_only_confirmed_expression_release_uses_offline_writer(self):
        self.assertEqual(self.run_command("senses", "publish", "--confirm", "a"*64,
                                         "--include-expressions").returncode, 0)
        self.assertIn("promoter python -m processing.learner_senses publish", self.log_lines()[-1])
        self.env["RUSLEX_GUIDED_MODEL"]="fixture/book"
        self.env["RUSLEX_REVIEWED_BOOK"]="f"*64
        result=self.run_command("book-finish","import_x","--confirm","--workers","1")
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(any("identity-audit run import_x --scope imported --model fixture/book" in line for line in self.log_lines()))

    def test_review_checks_default_to_no_network_or_writes(self):
        result = self.run_command("review-check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.log_lines()), 1)
        self.assertIn("rehearsal python -m processing.review_check inspect", self.log_lines()[0])
        self.assertNotEqual(self.run_command("review-check", "--confirm").returncode, 0)
        self.assertEqual(len(self.log_lines()), 1)

    def test_ocr_audit_only_uses_rehearsal(self):
        result = self.run_command("ocr-audit", "--text-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rehearsal python -m processing.cli ocr-audit --text-only", self.log_lines()[0])

    def test_baseline_only_uses_rehearsal(self):
        result = self.run_command("dictionary-baseline")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.log_lines()), 1)
        self.assertIn("rehearsal python -m processing.cli dictionary-baseline", self.log_lines()[0])

    def test_book_gaps_is_always_an_offline_rehearsal(self):
        result = self.run_command("book-gaps", "--meanings", "gaps_v1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.log_lines()), 1)
        self.assertIn("rehearsal python -m processing.cli book-gaps --meanings gaps_v1", self.log_lines()[0])

    def test_space_gate_runs_before_build_promoter_or_background_worker(self):
        checker = self.project / "scripts/storage.py"
        checker.write_text("import sys;sys.exit('Storage refused ' + sys.argv[-1])")
        for args, expected in (
            (("build",), "build"),
            (("book-reference-review", "apply", "trial", "--confirm"), "promoter"),
            (("background","test","book-run","test"), "worker"),
        ):
            result = self.run_command(*args)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("Storage refused " + expected, result.stderr)
        self.assertFalse(any("processing.cli" in line for line in self.log_lines()))
        result = self.run_command("book-reference-review","plan","trial")
        self.assertEqual(result.returncode,0,result.stderr)

    def test_first_use_prepares_state_only_once(self):
        self.assertEqual(self.run_command("version").returncode, 0)
        self.assertEqual(len(self.log_lines()), 2)
        self.assertIn("state-init", self.log_lines()[0])
        self.assertIn("opencode worker --version", self.log_lines()[1])

        self.assertEqual(self.run_command("version").returncode, 0)
        self.assertEqual(len(self.log_lines()), 3)
        self.assertNotIn("state-init", self.log_lines()[2])

    def test_repair_is_explicit_and_safe_to_repeat(self):
        result = self.run_command("repair-state")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.log_lines()), 1)
        self.assertIn("state-init", self.log_lines()[0])

    def test_stress_read_only_approval_plan_reaches_rehearsal(self):
        result = self.run_command(
            "stress", "ai-approval-plan", "stress43_trial2", "--approve", "21,93"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "compose -f docker-compose.processing.yml run --rm --no-deps "
            "rehearsal python -m processing.cli stress ai-approval-plan "
            "stress43_trial2 --approve 21,93"
        ])

    def test_participle_plan_is_offline_and_backfill_requires_promoter(self):
        self.assertEqual(self.run_command("participles", "plan", "--book", "technical_book2").returncode, 0)
        self.assertIn(
            "rehearsal python -m processing.cli participles plan --book technical_book2",
            self.log_lines()[-1],
        )
        self.assertEqual(self.run_command("participles", "backfill", "--confirm").returncode, 0)
        self.assertIn(
            "promoter python -m processing.cli participles backfill --confirm",
            self.log_lines()[-1],
        )

    def test_pos_repair_routes_to_offline_plan_and_confirmed_promoter(self):
        self.assertEqual(self.run_command("pos-repair", "plan", "--limit", "5").returncode, 0)
        self.assertIn(
            "rehearsal python -m processing.cli pos-repair plan --limit 5",
            self.log_lines()[-1],
        )
        self.assertEqual(
            self.run_command("pos-repair", "apply", "--confirm").returncode, 0
        )
        self.assertIn(
            "promoter python -m processing.cli pos-repair apply --confirm",
            self.log_lines()[-1],
        )

    def test_construction_stage_uses_offline_promoter(self):
        result = self.run_command(
            "constructions", "stage", "oldbook_pages_v3", "--confirm"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "compose -f docker-compose.processing.yml run --rm --no-deps "
            "promoter python -m processing.cli constructions stage "
            "oldbook_pages_v3 --confirm"
        ])

    def test_stress_apply_uses_promoter_not_worker(self):
        result = self.run_command(
            "stress", "ai-apply", "stress43_trial2", "--confirm", "--approve", "21,93"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "compose -f docker-compose.processing.yml run --rm --no-deps "
            "promoter python -m processing.cli stress ai-apply "
            "stress43_trial2 --confirm --approve 21,93"
        ])

    def test_book_finish_requires_confirmation_and_uses_separate_workers(self):
        missing = self.run_command("book-finish", "test_book")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(self.log_lines(), [])
        result = self.run_command("book-finish", "test_book", "--confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log_lines()
        self.assertEqual(len(calls), 13)
        self.assertIn("promoter python -m processing.cli dictionary-resolve prepare --confirm", calls[-2])
        self.assertIn("promoter python -m processing.cli dictionary-resolve apply --confirm", calls[-1])
        self.assertTrue(calls[0].endswith("media-init"))
        self.assertIn("promoter python -m processing.cli book-promote test_book --confirm",
                      calls[1])
        self.assertIn("state-init", calls[2])
        self.assertIn("promoter python -m processing.cli book-reconcile-new test_book --associate-only --confirm", calls[3])
        self.assertIn("worker python -m processing.cli book-stress-run test_book",
                      calls[4])
        self.assertIn("promoter python -m processing.cli book-stress-apply test_book --confirm",
                      calls[5])
        self.assertIn("worker python -m processing.cli book-families-run test_book", calls[6])
        self.assertIn("promoter python -m processing.cli book-families-apply test_book --confirm", calls[7])
        self.assertIn("worker python -m processing.cli book-paronyms-run test_book", calls[8])
        self.assertIn("promoter python -m processing.cli book-paronyms-apply test_book --confirm", calls[9])

        self.assertIn("promoter python -m processing.cli book-reconcile-new test_book --confirm", calls[10])

    def test_dictionary_finish_separates_model_and_database_roles(self):
        for args in [(), ("--confirm", "--workers", "4"), ("--confirm", "--model", "bad")]:
            self.assertNotEqual(self.run_command("dictionary-finish", *args).returncode, 0)
        self.assertEqual(self.log_lines(), [])
        result = self.run_command("dictionary-finish", "--confirm", "--reuse", "gaps_v1",
                                  "--model", "openai/gpt-6.3-astra", "--workers", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log_lines()
        self.assertIn("worker python -m processing.cli identity-audit run gaps_v1 --scope gaps --model openai/gpt-6.3-astra --workers 2", calls[-4])
        self.assertIn("promoter python -m processing.cli dictionary-resolve prepare --confirm", calls[-3])
        self.assertTrue(calls[-3].endswith("--reuse gaps_v1"))
        self.assertIn("worker python -m processing.cli dictionary-resolve run --model openai/gpt-6.3-astra --recovery-workspace gaps_v1 --workers 2", calls[-2])
        self.assertIn("-T promoter python -m processing.cli dictionary-resolve apply --confirm", calls[-1])

    def test_book_association_has_no_worker(self):
        self.assertEqual(self.run_command("book-associate").returncode, 0)
        self.assertIn("rehearsal python -m processing.cli book-associate", self.log_lines()[-1])
        self.assertEqual(self.run_command("book-associate", "--confirm").returncode, 0)
        self.assertIn("promoter python -m processing.cli book-associate --confirm", self.log_lines()[-1])

    def test_book_finish_worker_limit_only_passes_to_ai_stages(self):
        result = self.run_command("book-finish", "test_book", "--confirm", "--workers", "4")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log_lines(), [])
        result = self.run_command("book-finish", "test_book", "--confirm", "--workers", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in self.log_lines():
            if any(cmd in line for cmd in ("book-stress-run", "book-families-run", "book-paronyms-run")):
                self.assertTrue(line.endswith("--workers 3"))
            else:
                self.assertNotIn("--workers", line)

    def test_family_jobs_are_logged_background_analysis_and_offline_application(self):
        result = self.run_command("background", "families_job", "families", "run", "families_all_v1", "--model", "test/model")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-d --name ruslex-ai-families_job worker python -m processing.cli families run families_all_v1", self.log_lines()[-1])
        result = self.run_command("families", "apply", "families_all_v1", "--confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("promoter python -m processing.cli families apply families_all_v1 --confirm", self.log_lines()[-1])

    def test_paronym_stage_is_offline_and_audit_can_run_detached(self):
        result = self.run_command("paronyms", "stage", "paronym_audit", "--confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("promoter python -m processing.cli paronyms stage paronym_audit --confirm", self.log_lines()[-1])
        result = self.run_command("paronyms", "start", "paronym_audit", "--model", "test/model")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("run --rm --no-deps -d --name ruslex-paronyms-paronym_audit worker python -m processing.cli paronyms run paronym_audit --model test/model", self.log_lines()[-1])

    def test_background_accepts_ai_commands_and_rejects_live_writes(self):
        accepted = self.run_command("background", "book_ai", "book-run", "book2", "--model", "test/model")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn("--name ruslex-ai-book_ai worker python -m processing.cli book-run book2 --model test/model", self.log_lines()[-1])
        before = self.log_lines()
        rejected = self.run_command("background", "unsafe", "promote", "book2", "--confirm")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(self.log_lines(), before)

    def test_paronym_status_is_offline_noninteractive_and_never_initializes_state(self):
        result = self.run_command("paronyms", "status", "paronyms_all_v1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "compose -f docker-compose.processing.yml run --rm --no-deps -T "
            "rehearsal python -m processing.cli paronyms status paronyms_all_v1 --json"
        ])

    def test_paronym_stats_is_offline_and_only_reads_audit_results(self):
        result = self.run_command("paronyms", "stats", "paronyms_all_v1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines(), [
            "compose -f docker-compose.processing.yml run --rm --no-deps -T "
            "rehearsal python -m processing.cli paronyms stats paronyms_all_v1"
        ])

    def test_jobs_runs_on_host_without_starting_any_container(self):
        python = self.root / "bin" / "python3"
        python.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        python.chmod(0o755)
        result = self.run_command("jobs", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "scripts/processing_jobs.py --json")
        self.assertEqual(self.log_lines(), [])

    def test_persistent_logs_are_read_on_host_even_after_the_container_is_gone(self):
        python = self.root / "bin" / "python3"
        python.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        python.chmod(0o755)
        result = self.run_command("paronyms", "logs", "audit", "--tail", "20")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "scripts/processing_logs.py audit --task paronyms --tail 20")
        result = self.run_command("logs", "audit", "--runs")
        self.assertEqual(result.stdout.strip(), "scripts/processing_logs.py audit --runs")
        self.assertEqual(self.log_lines(), [])

    def test_antigravity_install_and_login_run_only_in_setup_service(self):
        self.assertEqual(self.run_command("antigravity", "install").returncode, 0)
        self.assertIn("state-init", self.log_lines()[0])
        self.assertIn("antigravity python -m processing.antigravity install", self.log_lines()[1])
        self.assertEqual(self.run_command("antigravity", "auth").returncode, 0)
        self.assertIn("antigravity python -m processing.antigravity auth", self.log_lines()[2])
        self.assertEqual(self.run_command("antigravity", "models").returncode, 0)
        self.assertIn("antigravity python -m processing.antigravity models", self.log_lines()[3])
        self.assertNotEqual(self.run_command("antigravity", "unknown").returncode, 0)
        self.assertEqual(len(self.log_lines()), 4)

    def test_antigravity_setup_has_only_its_own_state_mount(self):
        compose = (PROJECT / "docker-compose.processing.yml").read_text()
        setup = compose.split("  antigravity:\n", 1)[1].split("  rehearsal:", 1)[0]
        mounts = [line.strip() for line in setup.splitlines() if line.strip().startswith("-")]
        self.assertEqual(mounts, [
            '- "${DATA_ROOT}/processing/state/antigravity:/state/antigravity"'
        ])

    def test_bad_uid_does_not_launch_docker(self):
        (self.project / ".env").write_text(
            f"DATA_ROOT={self.data}\nPUID=0\nPGID=1234\n"
        )
        result = self.run_command("version")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not run as root", result.stderr)
        self.assertEqual(self.log_lines(), [])

    def test_bad_data_root_does_not_launch_docker(self):
        (self.project / ".env").write_text(
            "DATA_ROOT=relative/path\nPUID=1234\nPGID=1234\n"
        )
        result = self.run_command("version")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("absolute path", result.stderr)
        self.assertEqual(self.log_lines(), [])

    def test_model_flag_only_affects_reference_work_and_overrides_environment(self):
        self.env["RUSLEX_REFERENCE_MODEL"] = "openai/previous-astra"
        config = self.project / ".env"
        before = config.read_bytes()
        for bad in ("", "missing-provider", "openai/", "name//id", "a/b c"):
            self.assertNotEqual(self.run_command("book-finish","test_book","--confirm","--model",bad).returncode,0)
        self.assertEqual(self.log_lines(),[])
        model = "openrouter/catalog/model:free"
        result = self.run_command("book-finish", "test_book","--confirm","--workers","3","--model",model)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(config.read_bytes(),before)
        runs = [s for s in self.log_lines() if "worker python" in s]
        self.assertEqual(sum(model in s for s in runs),4)
        self.assertFalse(any("previous-astra" in s for s in self.log_lines()))
        for s in runs:
            if "book-stress" in s or "book-families" in s or "book-paronyms" in s:
                self.assertNotIn("--model",s)
        result = self.run_command("dictionary-finish","--confirm","--model","antigravity/custom")
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("--model antigravity/custom", self.log_lines()[-1])

    def test_reference_model_is_scoped_to_import_and_uses_separate_promoter(self):
        self.env["RUSLEX_REFERENCE_MODEL"] = "openai/test-astra"
        result = self.run_command(
            "book-finish", "test_book", "--confirm", "--workers", "2"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log_lines()
        self.assertIn("promoter python -m processing.cli dictionary-resolve apply --confirm --model openai/test-astra", calls.pop())
        self.assertIn("worker python -m processing.cli dictionary-resolve run --model openai/test-astra --recovery-workspace test_book --workers 2", calls.pop())
        self.assertIn("promoter python -m processing.cli dictionary-resolve prepare --confirm", calls.pop())
        self.assertIn("identity-audit run test_book --scope imported --model openai/test-astra --workers 2", calls[-7])
        self.assertIn("identity-audit apply test_book --scope imported --confirm", calls[-6])
        self.assertIn("book-reconcile-new test_book", calls[-5])
        self.assertIn(
            "worker python -m processing.cli book-reference-review run test_book --review-import --model openai/test-astra --workers 2",
            calls[-4],
        )
        self.assertIn(
            "promoter python -m processing.cli book-reference-review apply test_book --review-import --confirm",
            calls[-3],
        )
        self.assertIn("worker python -m processing.cli identity-audit run test_book --scope imported-gaps --model openai/test-astra --workers 2",calls[-2])
        self.assertIn("promoter python -m processing.cli identity-audit apply test_book --scope imported-gaps --confirm",calls[-1])


if __name__ == "__main__":
    unittest.main()
