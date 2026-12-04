import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "docker-pulls-badge.py"


def load_script():
    spec = importlib.util.spec_from_file_location("docker_pulls_badge", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MetricTests(unittest.TestCase):
    def test_formats_like_shields_and_rounds_down(self):
        metric = load_script().metric
        cases = {0: "0", 999: "999", 1000: "1k", 1099: "1k", 1100: "1.1k", 3165: "3.1k", 9999: "9.9k",
                 10000: "10k", 999999: "999k", 1000000: "1M", 1250000: "1.2M", 25000000: "25M",
                 3000000000: "3G"}
        for count, expected in cases.items():
            with self.subTest(count=count):
                self.assertEqual(metric(count), expected)


class BadgeScriptTests(unittest.TestCase):
    """Runs the script against a fake Docker Hub API."""

    def setUp(self):
        self.responses = {}
        responses = self.responses

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = responses.get(self.path, (404, {"message": "object not found"}))
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *arguments):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "badges" / "docker-pulls.json"

    def run_script(self):
        environment = os.environ | {"DOCKER_HUB_API": f"http://127.0.0.1:{self.server.server_port}/v2"}
        return subprocess.run([sys.executable, str(SCRIPT), str(self.output)], env=environment,
                              capture_output=True, text=True, timeout=60)

    def test_adds_both_backend_image_names(self):
        self.responses["/v2/repositories/maglane/backend/"] = (200, {"pull_count": 112})
        self.responses["/v2/repositories/kuuchen/magpie-backend/"] = (200, {"pull_count": 3053})

        result = self.run_script()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.output.read_text()),
                         {"schemaVersion": 1, "label": "docker pulls", "message": "3.1k", "color": "blue"})

    def test_keeps_the_previous_badge_when_a_count_cannot_be_read(self):
        self.responses["/v2/repositories/maglane/backend/"] = (200, {"pull_count": 112})
        self.responses["/v2/repositories/kuuchen/magpie-backend/"] = (500, {"message": "unavailable"})
        self.output.parent.mkdir(parents=True)
        self.output.write_text("previous badge\n")

        result = self.run_script()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Could not read Docker Hub pull counts", result.stderr)
        self.assertEqual(self.output.read_text(), "previous badge\n")

    def test_rejects_a_response_without_a_count(self):
        self.responses["/v2/repositories/maglane/backend/"] = (200, {"pull_count": None})
        self.responses["/v2/repositories/kuuchen/magpie-backend/"] = (200, {"pull_count": 3053})

        result = self.run_script()

        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
