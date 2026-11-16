"""Command-line helpers shared by client.py and server.py."""
from __future__ import annotations

import argparse
import sys

MIN_PORT = 1024     # ports below 1024 need administrator rights
MAX_PORT = 65535    # largest TCP port number


class UsageParser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors also say how to get full help.

    argparse already prints the usage line and exits with status 2 when
    an argument is missing or malformed; this adds a pointer to -h.
    """

    def error(self, message: str):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n"
                     f"Run 'python3 {self.prog} -h' for help.\n")


def port_number(text: str) -> int:
    """argparse type: a TCP port number from 1024 to 65535."""
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid port '{text}': use a number from {MIN_PORT} "
            f"to {MAX_PORT}") from None
    if not MIN_PORT <= port <= MAX_PORT:
        raise argparse.ArgumentTypeError(
            f"invalid port {port}: use a number from {MIN_PORT} "
            f"to {MAX_PORT}")
    return port


def hostname(text: str) -> str:
    """argparse type: a non-empty server hostname or IPv4 address."""
    host = text.strip()
    if not host:
        raise argparse.ArgumentTypeError("the server hostname is empty")
    return host
