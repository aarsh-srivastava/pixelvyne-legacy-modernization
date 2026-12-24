"""scripts/smoke_compose.sh: the check that the API does not answer on the network address.

Only a refused connection proves the localhost-only binding. Any answer, or even an accepted
connection, is a failure. An address that cannot be reached proves nothing, so it is a skip.

No Docker and no real network: the functions are taken from the script itself and run with a fake
curl that replays recorded output, and with the real curl against loopback sockets.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_compose.sh"
BASH = shutil.which("bash")
pytestmark = [
    pytest.mark.skipif(not SCRIPT.exists(), reason="the script is not in this checkout (the api image)"),
    pytest.mark.skipif(BASH is None or sys.platform == "win32", reason="needs a POSIX bash"),
]


def _function(name: str) -> str:
    """The script's own definition of a shell function, on one line or several."""
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) *\{{(?:.*\}}$|.*\n(?:.*\n)*?\}}$)", text, re.M)
    assert match, f"{name}() is not in {SCRIPT.name}"
    return match.group(0)


def _run(tmp_path, call: str, fake_curl: str = "", env: dict | None = None) -> list[str]:
    functions = "\n".join(_function(n) for n in ("say", "pass", "fail", "http", "lan_check"))
    program = f'set -u\nRESULT="$1"\nFAILED=0\n{functions}\n{fake_curl}\n{call}\necho "FAILED=$FAILED"\n'
    done = subprocess.run([BASH, "-c", program, "bash", str(tmp_path / "result.txt")],
                          capture_output=True, text=True, timeout=30, check=True, env=env)
    return done.stdout.splitlines()


def _curl(stderr: str, code: str, connected: str, status: int) -> str:
    """A fake curl: these lines on stderr, the -w line the script asked for, this exit status."""
    return (f"curl() {{ cat >&2 <<'END'\n{stderr}\nEND\n"
            f"printf '\\nprobe {code} {connected}\\n'; return {status}; }}")


REFUSED = [
    # curl 8
    "*   Trying 192.0.2.10:8000...\n"
    "* connect to 192.0.2.10 port 8000 from 192.0.2.10 port 51000 failed: Connection refused\n"
    "* Failed to connect to 192.0.2.10 port 8000 after 0 ms: Couldn't connect to server\n"
    "curl: (7) Failed to connect to 192.0.2.10 port 8000 after 0 ms: Couldn't connect to server",
    # curl 7
    "*   Trying 192.0.2.10:8000...\n"
    "* connect to 192.0.2.10 port 8000 failed: Connection refused\n"
    "curl: (7) Failed to connect to 192.0.2.10 port 8000: Connection refused",
]


@pytest.mark.parametrize("stderr", REFUSED, ids=["curl8", "curl7"])
def test_a_refused_connection_passes(tmp_path, stderr):
    out = _run(tmp_path, "lan_check 192.0.2.10 8000", _curl(stderr, "000", "0.000000", 7))
    assert out == ["PASS  the API does not answer on the network address 192.0.2.10 (connection refused)",
                   "FAILED=0"]


@pytest.mark.parametrize("code", ["200", "404", "503"])
def test_any_http_answer_fails(tmp_path, code):
    out = _run(tmp_path, "lan_check 192.0.2.10 8000", _curl("* Connected", code, "0.000310", 0))
    assert out == [f"FAIL  the API answered {code} on 192.0.2.10", "FAILED=1"]


@pytest.mark.parametrize("stderr, status", [
    ("curl: (52) Empty reply from server", 52),
    ("curl: (56) Recv failure: Connection reset by peer", 56),
    ("curl: (28) Operation timed out after 5000 milliseconds with 0 bytes received", 28),
], ids=["empty", "reset", "silent"])
def test_an_accepted_connection_fails_without_an_http_answer(tmp_path, stderr, status):
    out = _run(tmp_path, "lan_check 192.0.2.10 8000", _curl(stderr, "000", "0.000310", status))
    assert out == ["FAIL  port 8000 accepted a connection on 192.0.2.10", "FAILED=1"]


@pytest.mark.parametrize("stderr, status, reason", [
    ("* connect to 192.0.2.10 port 8000 failed: No route to host\n"
     "curl: (7) Failed to connect to 192.0.2.10 port 8000: No route to host", 7, "No route to host"),
    ("* Immediate connect fail for 192.0.2.10: Network is unreachable\n"
     "curl: (7) Couldn't connect to server", 7, "Network is unreachable"),
    ("curl: (28) Connection timed out after 5001 milliseconds", 28,
     "(28) Connection timed out after 5001 milliseconds"),
    ("curl: (6) Could not resolve host: 192.0.2.10", 6, "(6) Could not resolve host: 192.0.2.10"),
], ids=["no-route", "unreachable", "timeout", "invalid"])
def test_an_unusable_address_is_a_skip_not_a_pass(tmp_path, stderr, status, reason):
    out = _run(tmp_path, "lan_check 192.0.2.10 8000", _curl(stderr, "000", "0.000000", status))
    assert out == [f"SKIP  the network address 192.0.2.10 could not be checked: {reason}", "FAILED=0"]


def test_no_address_is_a_skip(tmp_path):
    out = _run(tmp_path, 'lan_check "" 8000', "curl() { echo called; }")
    assert out == ["SKIP  no network address found for the network check", "FAILED=0"]


def test_the_script_uses_the_check():
    assert '\nlan_check "$LAN" "$PV_API_PORT"\n' in SCRIPT.read_text(encoding="utf-8")


needs_curl = pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")


@pytest.fixture
def loopback():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock, sock.getsockname()[1]


@needs_curl
def test_real_curl_refused(tmp_path, loopback):
    _, port = loopback                                 # bound but not listening: refused
    out = _run(tmp_path, f"lan_check 127.0.0.1 {port}; http http://127.0.0.1:{port}/")
    assert out == ["PASS  the API does not answer on the network address 127.0.0.1 (connection refused)",
                   "000", "FAILED=0"]


@needs_curl
@pytest.mark.parametrize("reply, line", [
    (b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", "FAIL  the API answered 200 on 127.0.0.1"),
    (b"", "FAIL  port {port} accepted a connection on 127.0.0.1"),
], ids=["answer", "empty"])
def test_real_curl_connected(tmp_path, loopback, reply, line):
    sock, port = loopback
    sock.listen()

    def serve():
        conn, _ = sock.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    out = _run(tmp_path, f"lan_check 127.0.0.1 {port}")
    assert out == [line.format(port=port), "FAILED=1"]


@needs_curl
def test_a_configured_proxy_is_not_asked(tmp_path, loopback):
    """A proxy's own error page must not count as an answer from the API."""
    _, port = loopback
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy")}
    with socket.socket() as proxy:
        proxy.bind(("127.0.0.1", 0))
        proxy.listen()                                 # accepts, never answers
        env["http_proxy"] = f"http://127.0.0.1:{proxy.getsockname()[1]}"
        out = _run(tmp_path, f"lan_check 127.0.0.1 {port}", env=env)
    assert out[-1] == "FAILED=0" and out[0].startswith("PASS  ")
