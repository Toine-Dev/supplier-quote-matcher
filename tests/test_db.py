"""Tests for db.connect. No database needed.

A server that accepts the TCP connection but never answers is the case that
hangs: a closed port fails at once with or without a timeout. libpq's
connect_timeout is what turns the silent server into a fast error, so /health
and the container health check fail in seconds instead of hanging.
"""

import socket
import subprocess
import sys

CONNECT_TIMEOUT_S = 5  # from the brief: db.connect gets a 5 s connect timeout
HARD_LIMIT_S = 15  # the child is killed here; reaching it means connect hung

CHILD = """
import sys, time
import psycopg
from supplier_quote_matcher.config import Settings
from supplier_quote_matcher.db import connect

s = Settings(
    openai_api_key="unused",
    postgres_password="unused",
    postgres_host="127.0.0.1",
    postgres_port=int(sys.argv[1]),
)
t0 = time.monotonic()
try:
    with connect(s, register=False):
        pass
except psycopg.OperationalError:
    print(f"{time.monotonic() - t0:.2f}")
    sys.exit(0)
sys.exit("connected to a server that never answers?")
"""


def test_connect_gives_up_on_a_silent_server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)  # the kernel completes the handshake; nobody replies
        port = server.getsockname()[1]
        try:
            run = subprocess.run(
                [sys.executable, "-c", CHILD, str(port)],
                capture_output=True,
                text=True,
                timeout=HARD_LIMIT_S,
                check=False,  # the return code is asserted below, with stderr
            )
        except subprocess.TimeoutExpired:
            raise AssertionError(
                f"connect still waiting after {HARD_LIMIT_S} s: no connect timeout"
            ) from None
    assert run.returncode == 0, run.stderr
    elapsed = float(run.stdout.strip())
    assert CONNECT_TIMEOUT_S - 1 <= elapsed < CONNECT_TIMEOUT_S + 3
