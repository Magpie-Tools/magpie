import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

try:
    import resource
except ImportError:
    resource = None


ROOT = Path(__file__).resolve().parents[2]
DOCKER = shutil.which("docker")
PWSH = os.environ.get("MAGLANE_TEST_PWSH") or shutil.which("pwsh")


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
 case "$1" in
   -o) shift; dest="$1";;
   file://*) source="${1#file://}";;
   https://*) printf '%s\n' "$1" >>"$INSTALL_DOWNLOADS"; source="$INSTALL_FIXTURES/${1##*/}";;
 esac
 shift
done
cp "$source" "$dest"
""")
        self.executable("k6", "#!/bin/sh\necho 'unexpected k6 execution' >&2\nexit 99\n")
        self.environment = os.environ.copy()
        for name in list(self.environment):
            if name.startswith(("MAGLANE_", "MAGPIE_", "PERF_", "DB_", "COMPOSE_", "REDIS_")) or name in ("JWT_SECRET", "PROXY_ENCRYPTION_KEY"):
                self.environment.pop(name)
        self.environment.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "PROXY_ENCRYPTION_KEY": "existing-proxy-key-must-never-change-0123456789",
            "MAGLANE_COMPOSE_URL": (ROOT / "docker-compose.yml").as_uri(),
            "MAGLANE_PRODUCTION_COMPOSE_URL": (ROOT / "docker-compose.production.yml").as_uri(),
            "MAGLANE_ENV_EXAMPLE_URL": (ROOT / ".env.example").as_uri(),
            "PERF_ARTIFACT_DIR": str(self.directory / "artifacts"),
            "INSTALL_DOWNLOADS": str(self.directory / "downloads.log"),
            "INSTALL_FIXTURES": str(ROOT),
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
        result = self.run_script("install.sh", MAGLANE_INSTALL_DIR=str(directory), **overrides)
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
        result = self.run_script("update.sh", MAGLANE_INSTALL_DIR=str(first))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((first / ".env").read_text(), contents)

    def test_install_keeps_custom_jwt(self):
        directory = self.install("custom", JWT_SECRET="a-custom-jwt-secret-kept-across-upgrades")
        self.assertIn('JWT_SECRET="a-custom-jwt-secret-kept-across-upgrades"', (directory / ".env").read_text())

    def run_installer(self, powershell=False, **overrides):
        if not powershell:
            return self.run_script("install.sh", **overrides)
        driver = self.directory / "install-driver.ps1"
        driver.write_text('''
function Invoke-WebRequest {
  param([uri]$Uri, [string]$OutFile, [switch]$UseBasicParsing)
  $source = $Uri.LocalPath
  if ($Uri.Scheme -eq "https") {
    Add-Content -LiteralPath $env:INSTALL_DOWNLOADS $Uri.AbsoluteUri
    $source = Join-Path $env:INSTALL_FIXTURES (Split-Path -Leaf $Uri.AbsolutePath)
  }
  Copy-Item -LiteralPath $source -Destination $OutFile -Force
}
& $env:MAGLANE_TEST_INSTALL_SCRIPT
''')
        environment = self.environment | {"MAGLANE_TEST_INSTALL_SCRIPT": str(ROOT / "scripts/install.ps1")} | overrides
        return subprocess.run([PWSH, "-NoProfile", "-File", str(driver)], cwd=self.directory,
                              env=environment, capture_output=True, text=True, timeout=20)

    def assert_installer_defaults(self, powershell=False):
        result = self.run_installer(powershell, MAGLANE_COMPOSE_URL="", MAGLANE_PRODUCTION_COMPOSE_URL="",
                                    MAGLANE_ENV_EXAMPLE_URL="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        default_dir = self.directory / "maglane"
        self.assertEqual((self.directory / "downloads.log").read_text().splitlines(),
                         [f"https://raw.githubusercontent.com/maglane-io/maglane/refs/heads/master/{file}"
                          for file in ("docker-compose.yml", "docker-compose.production.yml", ".env.example")])
        contents = (default_dir / ".env").read_text()
        self.assertIn('DB_NAME="maglane"\n', contents)
        self.assertRegex(contents, r'DB_USERNAME="maglane_[a-z0-9]{12}"\n')
        self.assertIn("Maglane is up.", result.stdout)

    def assert_installer_overrides(self, powershell=False):
        new_dir, old_dir = self.directory / "new override", self.directory / "legacy override"
        result = self.run_installer(powershell, MAGLANE_INSTALL_DIR=str(new_dir), MAGPIE_INSTALL_DIR=str(old_dir),
                                    MAGPIE_BACKEND_IMAGE="registry/old-backend", MAGLANE_BACKEND_IMAGE="registry/new-backend",
                                    MAGPIE_FRONTEND_IMAGE="registry/legacy-frontend", MAGPIE_BACKEND_TAG="old-component",
                                    MAGLANE_BACKEND_TAG="new-component", MAGPIE_IMAGE_TAG="old-shared",
                                    MAGLANE_IMAGE_TAG="new-shared")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(old_dir.exists())
        contents = (new_dir / ".env").read_text()
        for key, value in {
            "MAGLANE_BACKEND_IMAGE": "registry/new-backend",
            "MAGLANE_FRONTEND_IMAGE": "registry/legacy-frontend",
            "MAGLANE_BACKEND_TAG": "new-component",
            "MAGLANE_FRONTEND_TAG": "new-shared",
        }.items():
            self.assertIn(f'{key}="{value}"\n', contents)
        self.assertNotIn("MAGPIE_", contents)

    def test_bash_installer_defaults_and_overrides(self):
        self.assert_installer_defaults()
        self.assert_installer_overrides()

    @unittest.skipUnless(PWSH, "pwsh is required to exercise the PowerShell installer")
    def test_powershell_installer_defaults_and_overrides(self):
        self.assert_installer_defaults(powershell=True)
        self.assert_installer_overrides(powershell=True)

    @unittest.skipUnless(DOCKER, "Docker Compose is required to verify interpolation")
    def test_compose_uses_maglane_defaults_and_prefers_new_env_names(self):
        command = [DOCKER, "compose", "--env-file", str(ROOT / ".env.example"),
                   "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"]
        def config(**overrides):
            result = subprocess.run(command, cwd=self.directory, env=self.environment | overrides,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["services"]

        services = config()
        self.assertEqual(services["backend"]["image"], "maglane/backend:latest")
        self.assertEqual(services["frontend"]["image"], "maglane/frontend:latest")
        self.assertEqual(services["postgres"]["environment"]["POSTGRES_DB"], "maglane")
        self.assertEqual(services["postgres"]["environment"]["POSTGRES_USER"], "maglane_user")
        self.assertEqual(services["backend"]["environment"]["REDIS_MASTER_NAME"], "maglane-master")

        legacy = {"MAGPIE_BACKEND_IMAGE": "registry/old-backend", "MAGPIE_BACKEND_TAG": "legacy-component",
                  "MAGPIE_IMAGE_TAG": "legacy-shared", "MAGPIE_INSTANCE_ID": "old-node", "MAGPIE_ENV": "production"}
        services = config(**legacy)
        self.assertEqual(services["backend"]["image"], "registry/old-backend:legacy-component")
        self.assertEqual(services["frontend"]["image"], "maglane/frontend:legacy-shared")
        self.assertEqual(services["backend"]["environment"]["MAGLANE_INSTANCE_ID"], "old-node")
        self.assertEqual(services["backend"]["environment"]["MAGLANE_ENV"], "production")

        services = config(**legacy, MAGLANE_BACKEND_IMAGE="registry/new-backend", MAGLANE_BACKEND_TAG="new-component",
                          MAGLANE_IMAGE_TAG="new-shared", MAGLANE_INSTANCE_ID="new-node", MAGLANE_ENV="development")
        self.assertEqual(services["backend"]["image"], "registry/new-backend:new-component")
        self.assertEqual(services["frontend"]["image"], "maglane/frontend:new-shared")
        self.assertEqual(services["backend"]["environment"]["MAGLANE_INSTANCE_ID"], "new-node")
        self.assertEqual(services["backend"]["environment"]["MAGLANE_ENV"], "development")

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
echo "k6 $(basename "$script") email=${MAGLANE_USER_EMAIL:-} password=${MAGLANE_USER_PASSWORD:-}" >>"$GATE_TEST_LOG"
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
        self.assertRegex(email, r"^perf-gate-\d{14}-\d+@maglane\.local$")
        self.assertGreaterEqual(len(password), 12)
        self.assertRegex(password, r"[a-z]")
        self.assertRegex(password, r"[A-Z]")
        self.assertRegex(password, r"\d")
        account_file = self.directory / "artifacts" / "perf-account.env"
        self.assertEqual(account_file.read_text(), f"MAGLANE_USER_EMAIL={email}\nMAGLANE_USER_PASSWORD={password}\n")
        self.assertEqual(account_file.stat().st_mode & 0o777, 0o600)

    def test_gate_keeps_a_supplied_token(self):
        calls = self.run_smoke_gate(MAGLANE_TOKEN="supplied-token")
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
