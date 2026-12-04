"""Run the shipped k6 suites against HTTP fixtures, including HTTP-200 failures."""

from collections import Counter
from email.parser import BytesParser
from email.policy import default as email_policy
import http.server
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
K6 = shutil.which("k6")
DOCUMENTATION_NETWORKS = [ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
MAX_GENERATED_POOL_SIZE = 3 * 254 * (65535 - 1024 + 1)
SUITES = {
    "read-path": {
        "PERF_RATE_PROXY_PAGE": "1", "PERF_RATE_PROXY_FILTERS": "1",
        "PERF_RATE_DASHBOARD": "1", "PERF_RATE_GRAPHQL_VIEWER": "1", "PERF_RATE_PROXY_STATS": "1",
        "PERF_VUS_PROXY_PAGE": "1", "PERF_VUS_PROXY_FILTERS": "1", "PERF_VUS_DASHBOARD": "1",
        "PERF_VUS_GRAPHQL_VIEWER": "1", "PERF_VUS_PROXY_STATS": "1",
        "PERF_MAX_VUS_PROXY_PAGE": "1", "PERF_MAX_VUS_PROXY_FILTERS": "1", "PERF_MAX_VUS_DASHBOARD": "1",
        "PERF_MAX_VUS_GRAPHQL_VIEWER": "1", "PERF_MAX_VUS_PROXY_STATS": "1",
    },
    "write-path": {
        "PERF_RATE_ADD_PROXIES": "1", "PERF_VUS_ADD_PROXIES": "1", "PERF_MAX_VUS_ADD_PROXIES": "1",
    },
    "mixed-soak": {
        "PERF_SOAK_RATE_PROXY_PAGE": "1", "PERF_SOAK_RATE_GRAPHQL": "1",
        "PERF_SOAK_RATE_PROXY_STATS": "1", "PERF_SOAK_RATE_ADD_PROXIES": "1",
        "PERF_SOAK_VUS_PROXY_PAGE": "1", "PERF_SOAK_VUS_GRAPHQL": "1",
        "PERF_SOAK_VUS_PROXY_STATS": "1", "PERF_SOAK_VUS_ADD_PROXIES": "1",
        "PERF_SOAK_MAX_VUS_PROXY_PAGE": "1", "PERF_SOAK_MAX_VUS_GRAPHQL": "1",
        "PERF_SOAK_MAX_VUS_PROXY_STATS": "1", "PERF_SOAK_MAX_VUS_ADD_PROXIES": "1",
    },
}
LOAD_SUITES = list(SUITES)
SUITES["seed"] = {}


def is_documentation_route(line):
    host, port = line.rsplit(":", 1)
    return any(ipaddress.ip_address(host) in net for net in DOCUMENTATION_NETWORKS) and 1024 <= int(port) <= 65535


class PerfHTTPFixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.respond(b"", [])

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        lines = []
        if urlsplit(self.path).path == "/api/addProxies":
            message = BytesParser(policy=email_policy).parsebytes(
                b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw,
            )
            for part in message.iter_parts():
                if part.get_filename():
                    lines.extend(line for line in part.get_payload(decode=True).decode().splitlines() if line.strip())
            with self.server.lock:
                self.server.proxy_batches.append(lines)
        self.respond(raw, lines)

    def respond(self, raw_request, uploaded):
        path = urlsplit(self.path).path
        fixture = self.server
        with fixture.lock:
            fixture.requests[path] += 1
            fixture.urls.append(self.path)
            if path == "/api/graphql":
                fixture.graphql_bodies.append(raw_request.decode())
            request_number = fixture.requests[path]
        mode = fixture.mode
        if path.startswith("/api/getProxyPage/"):
            body = {"proxies": [{"id": 1}], "total": 1}
            if mode == "missing-sample":
                body = {"proxies": [], "total": 0}
            elif mode == "page-malformed" and "pageSize=40" in self.path:
                body = {"proxies": None, "total": 1}
        elif path == "/api/proxyFilters":
            body = {} if mode == "filters-malformed" else {
                "countries": [], "types": [], "anonymityLevels": [], "tags": [],
            }
        elif path == "/api/graphql" and b"dashboardView" in raw_request:
            info = {} if mode == "dashboard-malformed" else {
                "totalChecks": 0, "checksThisMonth": 0, "totalScraped": 0,
            }
            body = {"data": {"viewer": {"dashboardView": {
                "status": "FRESH", "rebuilding": False, "collectedAt": None, "info": info,
                "recentProxyChecks": [], "fastestAliveProxies": [], "aliveCount": 0, "proxyCount": 1,
            }}}}
            if mode == "graphql-errors":
                body["errors"] = [{"message": "Deliberate HTTP-200 application error"}]
            elif mode == "graphql-null":
                body["data"]["viewer"] = None
        elif path == "/api/graphql":
            body = {"data": {"viewer": {"id": "1", "role": "admin", "proxyCount": 1}}}
            if mode == "graphql-errors":
                body["errors"] = [{"message": "Deliberate HTTP-200 application error"}]
            elif mode == "graphql-null":
                body["data"]["viewer"] = None
        elif path == "/api/proxies/1/statistics":
            body = {"statistics": {} if mode == "statistics-malformed" else [], "total": 0, "page": 1,
                    "page_size": 20, "counts": {"alive": 0, "dead": 0}, "options": {"protocols": [], "judges": []}}
        elif path == "/api/addProxies":
            body = {"proxyCount": len(uploaded), "details": {
                "submittedCount": len(uploaded), "parsedCount": len(uploaded), "blacklistedCount": 0,
                "processingMs": 1,
            }}
            if mode == "import-malformed" or (mode == "import-first-malformed" and request_number == 1):
                body = {}
            elif mode == "import-null-details":
                body["details"] = None
        else:
            raise AssertionError("Unexpected fixture request: " + self.path)
        if fixture.slow_path == path and "pageSize=50" not in self.path:
            time.sleep(0.2)
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@unittest.skipUnless(K6, "Install k6 to run performance-gate command regressions")
class PerfGateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        evidence = os.environ.get("MAGLANE_TEST_PERF_ARTIFACT_DIR")
        self.evidence = Path(evidence) if evidence else None
        if self.evidence:
            self.evidence.mkdir(parents=True, exist_ok=True)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PerfHTTPFixture)
        self.server.mode = "valid"
        self.server.slow_path = None
        self.server.requests = Counter()
        self.server.urls = []
        self.server.graphql_bodies = []
        self.server.proxy_batches = []
        self.server.lock = threading.Lock()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run_suite(self, suite, mode="valid", **overrides):
        self.server.mode = mode
        self.server.requests.clear()
        self.server.urls.clear()
        self.server.graphql_bodies.clear()
        self.server.proxy_batches.clear()
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("MAGLANE_", "PERF_", "K6_"))}
        environment.update({
            "MAGLANE_BASE_URL": f"http://127.0.0.1:{self.server.server_port}",
            "MAGLANE_TOKEN": "isolated-fixture-token",
            "PERF_DURATION": "1s", "PERF_SOAK_DURATION": "1s",
            "PERF_PROXY_BATCH_SIZE": "2", "PERF_SOAK_PROXY_BATCH_SIZE": "2",
            **SUITES[suite], **overrides,
        })
        summary_path = self.directory / "summary.json"
        summary_path.unlink(missing_ok=True)
        result = subprocess.run([
            K6, "run", "--quiet", "--no-usage-report", "--summary-export", str(summary_path),
            str(ROOT / "scripts/perf/k6" / (suite + ".js")),
        ], env=environment, capture_output=True, text=True, timeout=20)
        summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
        if self.evidence:
            name = f"{self._testMethodName}-{suite}-{mode}"
            (self.evidence / (name + ".log")).write_text(result.stdout + result.stderr)
            (self.evidence / (name + ".json")).write_text(json.dumps({
                "exit_code": result.returncode, "summary": summary, "requests": dict(self.server.requests),
            }, indent=2) + "\n")
        return result, summary.get("metrics", {})

    def test_valid_responses_pass_and_statistics_requests_run(self):
        for suite in LOAD_SUITES:
            with self.subTest(suite=suite):
                result, metrics = self.run_suite(suite)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(metrics["checks"]["fails"], 0)
                self.assertEqual(metrics["perf_invalid_responses"]["value"], 0)
                if suite != "write-path":
                    self.assertGreater(self.server.requests["/api/proxies/1/statistics"], 0)

    def test_read_requests_match_the_frontend_defaults(self):
        result, _ = self.run_suite("read-path")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("/api/getProxyPage/1?pageSize=40&includeHealth=false&includeReputation=true", self.server.urls)
        self.assertIn("/api/proxies/1/statistics?page=1&page_size=20&sort=checked&order=desc", self.server.urls)
        dashboard = [body for body in self.server.graphql_bodies if "dashboardView" in body]
        self.assertTrue(dashboard)
        for field in ("judgeValidProxies", "countryBreakdown", "proxyHistory(limit: 168)", "scrapeSourceCount"):
            self.assertIn(field, dashboard[0])

    def test_http_200_application_errors_fail_k6(self):
        cases = {
            "graphql-errors": ["read-path", "mixed-soak"],
            "graphql-null": ["read-path", "mixed-soak"],
            "statistics-malformed": ["read-path", "mixed-soak"],
            "import-malformed": ["write-path", "mixed-soak"],
            "import-null-details": ["write-path", "mixed-soak"],
            "filters-malformed": ["read-path"],
            "dashboard-malformed": ["read-path"],
            "page-malformed": ["read-path", "mixed-soak"],
        }
        for mode, suites in cases.items():
            for suite in suites:
                with self.subTest(suite=suite, mode=mode):
                    result, metrics = self.run_suite(suite, mode)
                    self.assertEqual(result.returncode, 99, result.stdout + result.stderr)
                    self.assertEqual(metrics["http_req_failed"]["value"], 0)
                    self.assertGreater(metrics["perf_invalid_responses"]["value"], 0)
                    self.assertIn("perf_invalid_responses", result.stderr)

    def test_invalid_responses_within_the_error_budget_pass(self):
        result, metrics = self.run_suite(
            "write-path", "import-first-malformed", PERF_DURATION="3s", PERF_RATE_ADD_PROXIES="50",
            PERF_VUS_ADD_PROXIES="5", PERF_MAX_VUS_ADD_PROXIES="10", PERF_MAX_DROPPED_ITERATION_RATIO="0.5",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreater(metrics["checks"]["fails"], 0)
        self.assertGreater(metrics["perf_invalid_responses"]["value"], 0)
        self.assertLess(metrics["perf_invalid_responses"]["value"], 0.02)

    def test_missing_sample_fails_setup_without_substituting_list_requests(self):
        for suite, metric in [("read-path", "perf_missing_sample_proxy"),
                              ("mixed-soak", "perf_soak_missing_sample_proxy")]:
            with self.subTest(suite=suite):
                result, metrics = self.run_suite(suite, "missing-sample")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Run k6/seed.js with the same account first", result.stderr)
                self.assertEqual(metrics[metric]["value"], 1)
                self.assertEqual(dict(self.server.requests), {"/api/getProxyPage/1": 1})

    def test_dropped_arrivals_fail_each_suite(self):
        for suite, rate, path in [
            ("read-path", "PERF_RATE_PROXY_PAGE", "/api/getProxyPage/1"),
            ("write-path", "PERF_RATE_ADD_PROXIES", "/api/addProxies"),
            ("mixed-soak", "PERF_SOAK_RATE_PROXY_PAGE", "/api/getProxyPage/1"),
        ]:
            with self.subTest(suite=suite):
                self.server.slow_path = path
                result, metrics = self.run_suite(suite, **{rate: "20"})
                self.assertEqual(result.returncode, 99, result.stdout + result.stderr)
                self.assertEqual(metrics["checks"]["fails"], 0)
                self.assertGreater(metrics["dropped_iterations"]["count"], 0)
                self.assertIn("dropped_iterations", result.stderr)

    def test_dropped_arrival_ratio_can_allow_known_drops(self):
        self.server.slow_path = "/api/addProxies"
        result, metrics = self.run_suite("write-path", PERF_RATE_ADD_PROXIES="20",
                                         PERF_MAX_DROPPED_ITERATION_RATIO="0.99")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreater(metrics["dropped_iterations"]["count"], 0)

    def test_invalid_dropped_arrival_ratios_fail_before_requests(self):
        for ratio in ["-0.1", "1", "1.5", "1oops", "abc"]:
            with self.subTest(ratio=ratio):
                result, _ = self.run_suite("write-path", PERF_MAX_DROPPED_ITERATION_RATIO=ratio)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PERF_MAX_DROPPED_ITERATION_RATIO must be a number", result.stderr)
                self.assertEqual(dict(self.server.requests), {})
        result, _ = self.run_suite("write-path", PERF_MAX_DROPPED_ITERATIONS="10")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("replaced by PERF_MAX_DROPPED_ITERATION_RATIO", result.stderr)
        self.assertEqual(dict(self.server.requests), {})

    def test_seed_imports_the_whole_pool_once(self):
        result, metrics = self.run_suite("seed", PERF_PROXY_POOL_SIZE="7", PERF_SEED_BATCH_SIZE="3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(metrics["checks"]["fails"], 0)
        self.assertEqual([len(batch) for batch in self.server.proxy_batches], [3, 3, 1])
        routes = [line for batch in self.server.proxy_batches for line in batch]
        self.assertEqual(len(set(routes)), 7)
        self.assertTrue(all(is_documentation_route(route) for route in routes), routes)
        self.assertEqual(self.server.requests["/api/getProxyPage/1"], 1)

    def test_seed_fails_when_no_proxy_is_visible_or_import_is_invalid(self):
        for mode, message in [("missing-sample", "No proxy is visible after seeding"),
                              ("import-malformed", "Seeding failed at pool entry 0")]:
            with self.subTest(mode=mode):
                result, _ = self.run_suite("seed", mode, PERF_PROXY_POOL_SIZE="4")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)

    def test_generated_pool_is_finite_and_never_routable(self):
        for suite, rate in [("write-path", "PERF_RATE_ADD_PROXIES"), ("mixed-soak", "PERF_SOAK_RATE_ADD_PROXIES")]:
            with self.subTest(suite=suite):
                result, _ = self.run_suite(suite, PERF_PROXY_POOL_SIZE="3", PERF_DURATION="2s",
                                           PERF_SOAK_DURATION="2s", **{rate: "5"})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                routes = [line for batch in self.server.proxy_batches for line in batch]
                self.assertGreater(len(routes), 3)
                self.assertEqual(len(set(routes)), 3)
                self.assertTrue(all(is_documentation_route(route) for route in routes), routes)

    def test_invalid_pool_settings_fail_before_requests(self):
        for size in ["0", "-3", "abc", str(MAX_GENERATED_POOL_SIZE + 1)]:
            with self.subTest(size=size):
                result, _ = self.run_suite("write-path", PERF_PROXY_POOL_SIZE=size)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"PERF_PROXY_POOL_SIZE must be an integer from 1 to {MAX_GENERATED_POOL_SIZE}",
                              result.stderr)
                self.assertEqual(dict(self.server.requests), {})
        fixture = self.directory / "controlled-proxies.txt"
        fixture.write_text("192.0.2.10:8080\n")
        result, _ = self.run_suite("write-path", PERF_PROXY_FIXTURE_FILE=str(fixture), PERF_PROXY_POOL_SIZE="5")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Set PERF_PROXY_FIXTURE_FILE or PERF_PROXY_POOL_SIZE, not both", result.stderr)
        self.assertEqual(dict(self.server.requests), {})

    def test_controlled_fixture_pool_supplies_import_batches(self):
        fixture = self.directory / "controlled-proxies.txt"
        for lines in [["192.0.2.10:8080"], ["192.0.2.10:8080", "user:pass@192.0.2.11:8080"]]:
            with self.subTest(lines=lines):
                fixture.write_text("\r\n".join(lines) + "\r\n\r\n")
                result, _ = self.run_suite("write-path", PERF_PROXY_FIXTURE_FILE=str(fixture))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertGreater(len(self.server.proxy_batches), 0)
                for batch in self.server.proxy_batches:
                    self.assertEqual(len(batch), 2)
                    self.assertEqual(set(batch), set(lines))

    def test_empty_controlled_fixture_fails_before_requests(self):
        fixture = self.directory / "empty-proxies.txt"
        fixture.write_text("\n \n")
        result, _ = self.run_suite("write-path", PERF_PROXY_FIXTURE_FILE=str(fixture))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PERF_PROXY_FIXTURE_FILE must contain at least one proxy", result.stderr)
        self.assertEqual(dict(self.server.requests), {})


if __name__ == "__main__":
    unittest.main()
