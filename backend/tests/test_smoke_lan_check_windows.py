"""scripts/smoke_compose.ps1: the check that the API does not answer on the network address.

The same rule as the Bash script: only a refused connection proves the localhost-only binding. Any
answer, or even an accepted connection, is a failure. An address that cannot be reached proves
nothing, so it is a skip.

No Docker and no real network: the functions are taken from the script itself and run in PowerShell
(Windows PowerShell on Windows, PowerShell 7 elsewhere, as on the CI runners), against loopback
sockets or with the connection attempt replaced.
"""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_compose.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="the script is not in this checkout (the api image)")
needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="needs PowerShell")


def _function(name: str) -> str:
    """The script's own definition of a function, on one line or several."""
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^function {name}\b(?:.*\}}$|.*\n(?:.*\n)*?\}}$)", text, re.M)
    assert match, f"{name} is not in {SCRIPT.name}"
    return match.group(0)


def _run(tmp_path, call: str, replace: str = "") -> list[str]:
    functions = "\n".join(_function(n) for n in ("Say", "Pass", "Fail", "Http", "TryConnect", "LanCheck"))
    program = tmp_path / "check.ps1"
    program.write_text(f'$Result = Join-Path $PSScriptRoot "result.txt"\n$script:Failed = $false\n{functions}\n'
                       f'{replace}\n{call}\nWrite-Host "Failed=$($script:Failed)"\n', encoding="utf-8")
    done = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(program)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and not done.stderr, done.stderr
    return done.stdout.splitlines()


@pytest.fixture
def loopback():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock, sock.getsockname()[1]


@needs_powershell
def test_a_refused_connection_passes(tmp_path, loopback):
    _, port = loopback                                 # bound but not listening: refused
    assert _run(tmp_path, f"LanCheck 127.0.0.1 {port}") == [
        "PASS  the API does not answer on the network address 127.0.0.1 (connection refused)", "Failed=False"]


@needs_powershell
@pytest.mark.parametrize("reply, line", [
    (b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", "FAIL  the API answered 200 on 127.0.0.1"),
    (b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
     "FAIL  the API answered 503 on 127.0.0.1"),
    (b"", "FAIL  port {port} accepted a connection on 127.0.0.1"),
], ids=["200", "503", "no-answer"])
def test_an_accepted_connection_fails_whatever_it_answers(tmp_path, loopback, reply, line):
    sock, port = loopback
    sock.listen()

    def serve():
        while True:                                    # the connection test first, then the request
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                if conn.recv(4096):
                    conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    assert _run(tmp_path, f"LanCheck 127.0.0.1 {port}") == [line.format(port=port), "Failed=True"]


@needs_powershell
@pytest.mark.parametrize("outcome", ["HostUnreachable", "NetworkUnreachable", "TimedOut", "AddressNotAvailable", "HostNotFound"])
def test_an_unusable_address_is_a_skip_not_a_pass(tmp_path, outcome):
    replace = f'function TryConnect($address, $port) {{ "{outcome}" }}\nfunction Http($url) {{ 0 }}'
    assert _run(tmp_path, "LanCheck 192.0.2.10 8000", replace) == [
        f"SKIP  the network address 192.0.2.10 could not be checked: {outcome}", "Failed=False"]


@needs_powershell
def test_a_real_address_error_is_not_read_as_a_refusal(tmp_path):
    """TCP to a broadcast address fails at once, without any network traffic."""
    out = _run(tmp_path, "LanCheck 255.255.255.255 8000")
    assert out[0].startswith("SKIP  the network address 255.255.255.255 could not be checked: ") and out[1] == "Failed=False"


@needs_powershell
def test_no_address_is_a_skip(tmp_path):
    assert _run(tmp_path, "LanCheck $null 8000") == ["SKIP  no network address found for the network check", "Failed=False"]


def test_the_script_uses_the_check():
    assert '\n  LanCheck $lan $Ports["api"]\n' in SCRIPT.read_text(encoding="utf-8")
