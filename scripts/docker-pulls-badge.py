#!/usr/bin/env python3
"""Write the README's Docker pulls badge as a shields.io endpoint file.

Maglane was called Magpie, and its backend image was kuuchen/magpie-backend.
The badge adds the pulls of both backend image names so the count keeps the
project's history. Only the backend is counted: every installation pulls the
backend and the frontend, so adding the frontend would count it twice.

Usage: docker-pulls-badge.py OUTPUT_FILE

When a count cannot be read, the script exits with an error and leaves
OUTPUT_FILE unchanged, so the badge keeps its last good value.
"""

import json
import os
from pathlib import Path
import sys
import urllib.request

REPOSITORIES = ("maglane/backend", "kuuchen/magpie-backend")
API = os.environ.get("DOCKER_HUB_API", "https://hub.docker.com/v2").rstrip("/")


def pull_count(repository):
    with urllib.request.urlopen(f"{API}/repositories/{repository}/", timeout=30) as response:
        count = json.load(response).get("pull_count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"{repository} returned an unexpected pull_count: {count!r}")
    return count


def metric(count):
    """Format a count like shields.io does (999, 3.1k, 12k, 1.2M), rounding down so it never overstates."""
    for divisor, suffix in ((10**9, "G"), (10**6, "M"), (10**3, "k")):
        if count >= divisor:
            if count >= 10 * divisor:
                return f"{count // divisor}{suffix}"
            whole, tenth = divmod(count * 10 // divisor, 10)
            return f"{whole}.{tenth}{suffix}" if tenth else f"{whole}{suffix}"
    return str(count)


def main(arguments):
    if len(arguments) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    output = Path(arguments[0])
    try:
        total = sum(pull_count(repository) for repository in REPOSITORIES)
    except Exception as error:  # Any failure keeps the previous badge.
        print(f"Could not read Docker Hub pull counts: {error}", file=sys.stderr)
        return 1

    badge = {"schemaVersion": 1, "label": "docker pulls", "message": metric(total), "color": "blue"}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(badge, indent=2) + "\n")
    print(f"{total} pulls across {', '.join(REPOSITORIES)}: {badge['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
