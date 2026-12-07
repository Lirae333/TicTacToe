"""client.py and server.py run as real processes: CLI and end to end."""
from __future__ import annotations

import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory()


def setUpModule():
    """Child client processes keep session tokens in a temp file."""
    os.environ["TICTACTOE_SESSION_FILE"] = os.path.join(_TMP.name, "s.json")


def tearDownModule():
    os.environ.pop("TICTACTOE_SESSION_FILE", None)
    _TMP.cleanup()


def run(script: str, *args: str, input_text: str | None = None,
        timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / script), *args],
                          input=input_text, capture_output=True, text=True,
                          timeout=timeout, cwd=ROOT)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ServerProcess:
    """server.py in a child process, with its output collected."""

    def __init__(self, port: int) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "-p", str(port)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            cwd=ROOT)
        self.lines = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.wait_for("listening on 0.0.0.0")

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line)

    def output(self) -> str:
        return "".join(self.lines)

    def wait_for(self, text: str, timeout: float = 10) -> None:
        deadline = time.monotonic() + timeout
        while text not in self.output():
            if time.monotonic() > deadline:
                raise AssertionError(f"server never printed {text!r}:\n"
                                     f"{self.output()}")
            time.sleep(0.05)

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)        # same as Ctrl-C
        status = self.proc.wait(timeout=10)
        self.reader.join(timeout=5)                     # output drained
        self.proc.stdout.close()
        return status


class ClientCliTests(unittest.TestCase):

    def test_help(self):
        result = run("client.py", "-h")
        self.assertEqual(result.returncode, 0)
        self.assertIn("-i SERVER_HOSTNAME_OR_IP", result.stdout)
        self.assertIn("-p PORT", result.stdout)

    def test_missing_arguments_show_usage(self):
        result = run("client.py")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: client.py", result.stderr)
        self.assertIn("required: -i", result.stderr)
        self.assertIn("Run 'python3 client.py -h' for help.", result.stderr)

    def test_bad_port_numbers_are_rejected(self):
        for port in ("80", "70000", "http"):
            with self.subTest(port):
                result = run("client.py", "-i", "localhost", "-p", port)
                self.assertEqual(result.returncode, 2)
                self.assertIn("1024 to 65535", result.stderr)

    def test_dns_failure_is_graceful(self):
        result = run("client.py", "-i", "no-such-host.invalid", "-p", "5457")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[ERROR] Unable to resolve DNS hostname "
                      "'no-such-host.invalid'.", result.stdout)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_connection_refused_is_graceful(self):
        result = run("client.py", "-i", "127.0.0.1", "-p", str(free_port()))
        self.assertEqual(result.returncode, 1)
        self.assertIn("[ERROR] Could not connect", result.stdout)
        self.assertNotIn("Traceback", result.stdout + result.stderr)


class ServerCliTests(unittest.TestCase):

    def test_help(self):
        result = run("server.py", "-h")
        self.assertEqual(result.returncode, 0)
        self.assertIn("-p PORT", result.stdout)
        self.assertIn("0.0.0.0", result.stdout)

    def test_missing_port_shows_usage(self):
        result = run("server.py")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: server.py", result.stderr)
        self.assertIn("required: -p", result.stderr)

    def test_port_out_of_range(self):
        result = run("server.py", "-p", "1023")
        self.assertEqual(result.returncode, 2)
        self.assertIn("1024 to 65535", result.stderr)

    def test_port_already_in_use(self):
        with socket.socket() as blocker:
            blocker.bind(("0.0.0.0", 0))
            blocker.listen()
            port = blocker.getsockname()[1]
            result = run("server.py", "-p", str(port))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Cannot listen", result.stdout)


class EndToEndTest(unittest.TestCase):

    def test_real_client_registers_waits_and_quits(self):
        port = free_port()
        server = ServerProcess(port)
        try:
            result = run("client.py", "-i", "localhost", "-p", str(port),
                         input_text="Alice\nquit\n")
            server.wait_for("FSM T4")
        finally:
            status = server.stop()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Resolved localhost to 127.0.0.1", result.stdout)
        self.assertIn("Registered with the server as 'Alice'.", result.stdout)
        self.assertIn("Waiting for Player 2 to connect...", result.stdout)
        self.assertIn("You left the game. Goodbye!", result.stdout)
        log = server.output()
        self.assertIn("FSM T1  INIT -> WAITING_FOR_PLAYERS", log)
        self.assertIn("FSM T2  WAITING_FOR_PLAYERS -> WAITING_FOR_PLAYERS: "
                      "Alice registered as PLAYER_1 (X)", log)
        self.assertIn("<- Alice: DISCONNECT (Player quit)", log)
        self.assertIn("Server stopped.", log)
        self.assertEqual(status, 0)


if __name__ == "__main__":
    unittest.main()
