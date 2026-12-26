# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only, synthetic listener fixture for preview screenshots. Never installed."""

import json
import sys

EXAMPLES = [
    (3000, "TCP", "127.0.0.1", "node", "alex", 24103, ""),
    (5173, "TCP", "127.0.0.1", "vite", "alex", 24715, ""),
    (5353, "UDP", "0.0.0.0", "avahi-daemon", "avahi", 1142, "avahi-daemon.service"),
    (5432, "TCP", "::1", "postgres", "postgres", 8204, "postgresql.service"),
    (6379, "TCP", "127.0.0.1", "redis-server", "alex", 15721, "redis.service"),
    (8000, "TCP", "0.0.0.0", "python3", "alex", 25306, ""),
    (8080, "TCP", "127.0.0.1", "caddy", "alex", 19225, "caddy.service"),
    (9000, "UDP", "::", "telemetry", "alex", 28903, ""),
    (9090, "TCP", "127.0.0.1", "prometheus", "alex", 19394, "prometheus.service"),
    (10245, "UDP", "::1", "relay", "alex", 30285, ""),
    (11434, "TCP", "127.0.0.1", "ollama", "ollama", 15877, "ollama.service"),
    (27017, "TCP", "127.0.0.1", "mongod", "mongodb", 15614, "mongod.service"),
]


def example():
    return dict(
        rows=[
            dict(
                port=port,
                protocol=proto,
                address=host,
                process=name,
                user=user,
                pid=pid,
                start=str(pid),
                service=unit,
                uid=1000 if user == "alex" else 200,
                inode=str(port),
                mine=user == "alex",
                handles=1,
                owners=1,
                related="",
                scope="",
                locked=""
                if user == "alex"
                else "This listener belongs to another user.",
            )
            for port, proto, host, name, user, pid, unit in EXAMPLES
        ],
        missing=[],
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["request"]:
        sys.stdin.read()
    print(json.dumps(example()))
