import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

try:
    import resource
except ImportError:
    resource = None


ROOT = Path(__file__).resolve().parents[2]


class ReleaseToolingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        # No images, services or downloads are touched by installer/gate tests.
        self.executable("docker", """#!/bin/sh
case "$*" in *inspect*) echo false;; esac
exit 0
""")
        self.executable("curl", """#!/bin/sh
while [ "$#" -gt 0 ]; do
 case "$1" in -o) shift; dest="$1";; file://*) source="${1#file://}";; esac
 shift
done
cp "$source" "$dest"
""")
        self.executable("k6", "#!/bin/sh\necho 'unexpected k6 execution' >&2\nexit 99\n")
        self.environment = os.environ.copy()
        for name in list(self.environment):
            if name.startswith(("MAGPIE_", "PERF_", "DB_")) or name in ("JWT_SECRET", "PROXY_ENCRYPTION_KEY"):
                self.environment.pop(name)
        self.environment.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "PROXY_ENCRYPTION_KEY": "existing-proxy-key-must-never-change-0123456789",
            "MAGPIE_COMPOSE_URL": (ROOT / "docker-compose.yml").as_uri(),
            "MAGPIE_PRODUCTION_COMPOSE_URL": (ROOT / "docker-compose.production.yml").as_uri(),
            "MAGPIE_ENV_EXAMPLE_URL": (ROOT / ".env.example").as_uri(),
            "PERF_ARTIFACT_DIR": str(self.directory / "artifacts"),
        })

    def executable(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def run_script(self, name, **overrides):
        environment = self.environment | overrides
        return subprocess.run(["bash", str(ROOT / "scripts" / name)], cwd=self.directory,
                              env=environment, capture_output=True, text=True, timeout=15)

    def install(self, name, **overrides):
        directory = self.directory / name
        result = self.run_script("install.sh", MAGPIE_INSTALL_DIR=str(directory), **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return directory

    def test_install_randomizes_jwt_and_update_preserves_both_secrets(self):
        first, second = self.install("first"), self.install("second")
        contents = (first / ".env").read_text()
        key = re.search(r'^JWT_SECRET="([0-9a-f]{64})"$', contents, re.M)
        self.assertIsNotNone(key)
        self.assertNotIn(key.group(1), (second / ".env").read_text())
        self.assertIn(self.environment["PROXY_ENCRYPTION_KEY"], contents)
        self.assertEqual((first / ".env").stat().st_mode & 0o777, 0o600)
        self.assertTrue((first / "docker-compose.production.yml").is_file())
        result = self.run_script("update.sh", MAGPIE_INSTALL_DIR=str(first))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((first / ".env").read_text(), contents)

    def test_install_keeps_custom_jwt(self):
        directory = self.install("custom", JWT_SECRET="a-custom-jwt-secret-kept-across-upgrades")
        self.assertIn('JWT_SECRET="a-custom-jwt-secret-kept-across-upgrades"', (directory / ".env").read_text())

    def test_release_gate_rejects_missing_soak_or_skipped_drops(self):
        for overrides in [{"PERF_SOAK_DURATION": "0"}, {"PERF_SOAK_DURATION": "2h"}, {"PERF_DROP_BUDGET_SOURCE": "skip"}]:
            result = self.run_script("perf/run-gate.sh", **overrides)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertNotIn("unexpected k6 execution", result.stderr)
            self.assertNotIn("PASS", result.stdout)

    def run_smoke_gate(self, **overrides):
        """Run the whole smoke gate against stub k6 and Docker, returning the call log."""
        log = self.directory / "gate-calls.log"
        log.write_text("")
        self.executable("k6", """#!/bin/sh
for script; do :; done
echo "k6 $(basename "$script") email=${MAGPIE_USER_EMAIL:-} password=${MAGPIE_USER_PASSWORD:-}" >>"$GATE_TEST_LOG"
""")
        self.executable("docker", """#!/bin/sh
case "$*" in
 *' ps -q '*) echo fixture-container;;
 *inspect*) echo true;;
 *' exec -T redis '*) echo snapshot >>"$GATE_TEST_LOG"; printf '0\\n0\\n';;
 *' exec -T postgres '*) printf '0|0|0|0|0\\n';;
esac
exit 0
""")
        result = self.run_script("perf/run-gate.sh", PERF_GATE_MODE="smoke", PERF_DROP_BUDGET_SOURCE="skip",
                                 GATE_TEST_LOG=str(log), **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return log.read_text().splitlines()

    def test_gate_seeds_one_shared_account_before_the_start_snapshot(self):
        calls = self.run_smoke_gate()
        self.assertEqual([call.split()[1] if call.startswith("k6 ") else call for call in calls],
                         ["seed.js", "snapshot", "read-path.js", "write-path.js", "mixed-soak.js", "snapshot"])
        accounts = {tuple(call.split()[2:]) for call in calls if call.startswith("k6 ")}
        self.assertEqual(len(accounts), 1)
        email, password = (field.split("=", 1)[1] for field in accounts.pop())
        self.assertRegex(email, r"^perf-gate-\d{14}-\d+@magpie\.local$")
        self.assertGreaterEqual(len(password), 12)
        self.assertRegex(password, r"[a-z]")
        self.assertRegex(password, r"[A-Z]")
        self.assertRegex(password, r"\d")
        account_file = self.directory / "artifacts" / "perf-account.env"
        self.assertEqual(account_file.read_text(), f"MAGPIE_USER_EMAIL={email}\nMAGPIE_USER_PASSWORD={password}\n")
        self.assertEqual(account_file.stat().st_mode & 0o777, 0o600)

    def test_gate_keeps_a_supplied_token(self):
        calls = self.run_smoke_gate(MAGPIE_TOKEN="supplied-token")
        self.assertTrue(all(call.endswith("email= password=") for call in calls if call.startswith("k6 ")), calls)
        self.assertFalse((self.directory / "artifacts" / "perf-account.env").exists())

    def test_release_drop_check_requires_evidence(self):
        for source in ["auto", "skip"]:
            result = self.run_script("perf/check-drop-budget.sh", PERF_DROP_BUDGET_SOURCE=source)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        result = self.run_script("perf/check-drop-budget.sh", PERF_GATE_MODE="smoke", PERF_DROP_BUDGET_SOURCE="skip")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_drop_budget_fails_for_empty_logs_and_overrun(self):
        log = self.directory / "backend.log"
        for contents, budget, expected in [("", "0", 1), ("\n\n", "0", 1), ("INFO backend started\n", "0", 0),
                                           ("WARN dropped_total=5\n", "0", 1), ("WARN dropped_total=5\n", "5", 0)]:
            log.write_text(contents)
            result = self.run_script("perf/check-drop-budget.sh", PERF_DROP_BUDGET_SOURCE="file",
                                     PERF_BACKEND_LOG_FILE=str(log), PERF_PROXY_STAT_DROPS_BUDGET=budget)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_drop_budget_keeps_peak_across_resets_and_multiple_counters(self):
        log = self.directory / "backend.log"
        log.write_text("WARN dropped_total=4\nINFO dropped_total=0 then dropped_total:9\nINFO dropped_total=0\n")
        result = self.run_script("perf/check-drop-budget.sh", PERF_DROP_BUDGET_SOURCE="file",
                                 PERF_BACKEND_LOG_FILE=str(log), PERF_PROXY_STAT_DROPS_BUDGET="8")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("proxy_statistics_dropped_total_max=9", result.stdout)

    def test_drop_budget_rejects_partial_logs_when_source_command_fails(self):
        self.executable("docker", """#!/bin/sh
case "$*" in
 *inspect*) echo true;;
 *' ps -q backend'*) echo fixture-backend;;
 *' logs '*) echo 'INFO backend started'; exit 9;;
esac
exit 0
""")
        result = self.run_script("perf/check-drop-budget.sh", PERF_DROP_BUDGET_SOURCE="compose")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("source failed or is empty", result.stderr)
        self.assertNotIn("PASS", result.stdout)

    @unittest.skipUnless(resource, "address-space limit regression requires POSIX resource limits")
    def test_large_drop_log_streams_with_bounded_memory(self):
        log = self.directory / "large-backend.log"
        with log.open("wb") as output:
            output.write(b"WARN dropped_total=7\n")
            block = b"INFO " + b"x" * (32768 - 6) + b"\n"
            for _ in range(2048):
                output.write(block)
            output.write(b"INFO dropped_total=0\n")
        environment = self.environment | {"PERF_DROP_BUDGET_SOURCE": "file", "PERF_BACKEND_LOG_FILE": str(log),
                                          "PERF_PROXY_STAT_DROPS_BUDGET": "7"}
        def limit_memory():
            resource.setrlimit(resource.RLIMIT_AS, (96 * 1024 * 1024, 96 * 1024 * 1024))
        result = subprocess.run(["bash", str(ROOT / "scripts/perf/check-drop-budget.sh")], env=environment,
                                capture_output=True, text=True, timeout=15, preexec_fn=limit_memory)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("proxy_statistics_dropped_total_max=7", result.stdout)


if __name__ == "__main__":
    unittest.main()
