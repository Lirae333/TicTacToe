"""Unit tests for client.py: DNS handling, input parsing, and display."""
from __future__ import annotations

import contextlib
import io
import socket
import unittest

from client import GameClient, parse_move, render_board, resolve_server
from protocol import build_game_start, build_state_update


class DnsTests(unittest.TestCase):

    def test_unresolvable_hostname_exits_cleanly_with_status_1(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as caught:
                resolve_server("no-such-host.invalid")    # RFC 6761 name
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("[ERROR] Unable to resolve DNS hostname "
                      "'no-such-host.invalid'.", out.getvalue())
        self.assertIn("('ip dns server' / 'ip host')", out.getvalue())

    def test_hostname_is_resolved_not_hardcoded(self):
        self.assertEqual(resolve_server("localhost"), "127.0.0.1")
        self.assertEqual(resolve_server("127.0.0.1"), "127.0.0.1")


class InputTests(unittest.TestCase):

    def test_parse_move(self):
        self.assertEqual(parse_move("1 2"), (1, 2))
        self.assertEqual(parse_move("1,2"), (1, 2))
        self.assertEqual(parse_move("  0 ,  2 "), (0, 2))
        self.assertEqual(parse_move("3 9"), (3, 9))     # server checks range
        for text in ("12", "a b", "1 2 3", "", "1"):
            self.assertIsNone(parse_move(text), text)


class DisplayTests(unittest.TestCase):

    def test_render_board(self):
        board = [["X", "O", "-"], ["-", "X", "-"], ["-", "-", "O"]]
        self.assertEqual(render_board(board), "\n".join([
            "     0   1   2",
            "  0  X | O |  ",
            "    ---+---+---",
            "  1    | X |  ",
            "    ---+---+---",
            "  2    |   | O"]))

    def test_turn_status_scores_and_out_of_turn_guard(self):
        local, remote = socket.socketpair()
        self.addCleanup(local.close)
        self.addCleanup(remote.close)
        client = GameClient(local)
        client.view.alias = "Alice"
        board = [["-", "-", "-"], ["-", "O", "-"], ["-", "-", "-"]]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            client.handle(build_game_start(1, "PLAYER_1", "Alice", "Bob",
                                           "Bob", 60))
            client.handle(build_state_update(
                board, "Alice", 1,
                {"player_id": "Bob", "symbol": "O", "row": 1, "col": 1},
                {"Alice": 0, "Bob": 0}, 0))
        text = out.getvalue()
        self.assertIn("GAME 1: Alice (X) vs Bob (O)", text)
        self.assertIn("Bob played O at row 1, col 1.", text)
        self.assertIn("Score: Alice (X) 0 | Bob (O) 0 | Draws 0", text)
        self.assertIn(">> Your turn! You are X.", text)
        with client.view.lock:
            self.assertIsNone(client.move_problem())
            client.view.current_turn = "Bob"
            self.assertEqual(client.move_problem(),
                             "It's not your turn. Waiting for Bob...")


if __name__ == "__main__":
    unittest.main()
