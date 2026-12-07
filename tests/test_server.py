"""Integration tests: the real server over real TCP sockets on 127.0.0.1."""
from __future__ import annotations

import json
import logging
import socket
import struct
import threading
import time
import unittest

from framing import MAX_FRAME_BYTES, FrameReader, encode_frame
from game import new_board, winning_line
from protocol import build_connect, build_disconnect, build_move
from server import MAX_SESSIONS, Room, accept_loop, create_listener
from tests import blueprint


def setUpModule():
    logging.getLogger("server").setLevel(logging.ERROR)   # quiet test output


def without_timestamp(msg: dict) -> dict:
    return {key: value for key, value in msg.items() if key != "timestamp"}


class WireClient:
    """A bare protocol client used to drive the server in tests."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.reader = FrameReader()
        self.lines = []
        self.alias = None

    def send(self, msg: dict) -> None:
        self.sock.sendall(encode_frame(msg))

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def recv_line(self, timeout: float = 5.0) -> bytes:
        self.sock.settimeout(timeout)
        while not self.lines:
            data = self.sock.recv(4096)
            if not data:
                raise EOFError("the server closed the connection")
            self.lines.extend(self.reader.feed(data))
        return self.lines.pop(0)

    def recv(self, timeout: float = 5.0) -> dict:
        return json.loads(self.recv_line(timeout))

    def expect(self, msg_type: str, timeout: float = 5.0) -> dict:
        msg = self.recv(timeout)
        assert msg["msg_type"] == msg_type, f"wanted {msg_type}, got {msg}"
        return msg["payload"]

    def expect_error(self, code: str, fatal: bool = False) -> dict:
        payload = self.expect("ERROR")
        assert payload["code"] == code, payload
        assert payload["fatal"] is fatal, payload
        return payload

    def assert_silent(self, seconds: float = 0.3) -> None:
        """Nothing arrives for a while (e.g. an ERROR went elsewhere)."""
        try:
            line = self.recv_line(timeout=seconds)
        except socket.timeout:
            return
        raise AssertionError(f"unexpected message: {line!r}")

    def assert_closed(self, timeout: float = 5.0) -> None:
        """The server has closed this connection."""
        self.sock.settimeout(timeout)
        try:
            while self.sock.recv(4096):
                pass
        except ConnectionResetError:
            pass

    def abort(self) -> None:
        """Close with a TCP RST (SO_LINGER 0), like a crashed client."""
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                             struct.pack("ii", 1, 0))
        self.sock.close()

    def close(self) -> None:
        self.sock.close()


class Server:
    """A Room plus the accept loop on an ephemeral 127.0.0.1 port."""

    def __init__(self, **room_options) -> None:
        room_options.setdefault("choose_first", lambda aliases: aliases[0])
        self.room = Room(**room_options)
        self.listener = create_listener(0, host="127.0.0.1")
        self.port = self.listener.getsockname()[1]
        self.room.start()
        self.thread = threading.Thread(target=accept_loop,
                                       args=(self.listener, self.room),
                                       daemon=True)
        self.thread.start()
        self.clients = []

    def connect(self) -> WireClient:
        client = WireClient(self.port)
        self.clients.append(client)
        return client

    def join(self, alias: str, token: str | None = "default") -> WireClient:
        """Connect and send CONNECT.  By default each alias always uses
        the same session token, like a real client reading its token file.
        """
        if token == "default":
            token = f"token_{alias}_0123456789abcdef"
        client = self.connect()
        client.alias = alias
        client.send(build_connect(alias, token))
        return client

    def start_game(self, first: str = "Alice",
                   second: str = "Bob") -> tuple[WireClient, WireClient]:
        """Register two players and read the game-start messages."""
        a = self.join(first)
        a.expect("LOBBY_WAIT")
        b = self.join(second)
        for client in (a, b):
            client.expect("GAME_START")
            client.expect("STATE_UPDATE")
        return a, b

    def stop(self) -> None:
        self.room.shutdown()
        try:                            # wake the accept loop so it exits
            socket.create_connection(("127.0.0.1", self.port), 1).close()
        except OSError:
            pass
        self.thread.join(timeout=2)
        self.listener.close()
        for client in self.clients:
            client.close()


class ServerTestCase(unittest.TestCase):

    def make_server(self, **room_options) -> Server:
        server = Server(**room_options)
        self.addCleanup(server.stop)
        return server

    def play(self, moves, *clients) -> None:
        """Send each (client, row, col) move; all clients see the update."""
        for player, row, col in moves:
            player.send(build_move(player.alias, row, col))
            for client in clients:
                client.expect("STATE_UPDATE")

    def win_for_alice(self, alice, bob) -> list[dict]:
        """Alice completes row 0; returns each client's GAME_OVER."""
        self.play([(alice, 0, 0), (bob, 1, 0), (alice, 0, 1), (bob, 1, 1),
                   (alice, 0, 2)], alice, bob)
        return [client.expect("GAME_OVER") for client in (alice, bob)]

    def assert_paused(self, client, dropped: str) -> dict:
        """client is told the game is on hold until dropped reconnects."""
        state = client.expect("STATE_UPDATE")
        self.assertEqual(state["waiting_for"], dropped)
        self.assertEqual(state["message"],
                         f"{dropped} disconnected. Waiting for reconnect...")
        return state

    def assert_forfeit(self, winner, loser_alias: str, reason: str) -> None:
        over = winner.expect("GAME_OVER")
        self.assertEqual(over["result"], "FORFEIT")
        self.assertEqual(over["winner"], winner.alias)
        self.assertEqual(over["forfeit_reason"], reason)
        self.assertIsNone(over["next_game_in_s"])
        self.assertEqual(over["scores"][winner.alias], 1)
        lobby = winner.expect("LOBBY_WAIT")
        self.assertEqual(lobby["message"], f"{loser_alias} left the match. "
                                           "Waiting for a new opponent...")


class BlueprintSessionTest(ServerTestCase):

    def test_full_session_matches_blueprint_section_8_5(self):
        """Replay B 8.5: every server message must match (timestamps aside).

        Uses the real 60 s turn timer and 5 s next-game delay, so it takes
        about five seconds.
        """
        server = self.make_server()
        clients = {"C1": server.connect(), "C2": server.connect()}
        steps = blueprint.transcript("### 8.5 Full Session Transcript")
        self.assertGreater(len(steps), 15)
        for sender, receivers, body in steps:
            if sender != "S":
                clients[sender].send_raw(body.encode("utf-8") + b"\n")
                continue
            expected = without_timestamp(json.loads(body))
            for name in receivers:
                got = without_timestamp(clients[name].recv(timeout=10))
                self.assertEqual(got, expected)


class RegistrationTests(ServerTestCase):

    def test_idle_connection_does_not_block_other_clients(self):
        server = self.make_server()
        idle = server.connect()                 # connects, never registers
        alice, bob = server.start_game()
        self.play([(alice, 1, 1)], alice, bob)
        idle.assert_silent()

    def test_name_taken_invalid_name_and_room_full(self):
        server = self.make_server()
        alice = server.join("Alice")
        alice.expect("LOBBY_WAIT")
        second = server.connect()
        second.send(build_connect("Alice"))
        second.expect_error("NAME_TAKEN")
        second.send(build_connect("not valid"))
        second.expect_error("INVALID_NAME")
        second.send(build_move("x", 0, 0))      # MOVE before CONNECT
        second.expect_error("UNEXPECTED_MESSAGE")
        second.send(build_connect("Bob"))       # retry with a free name
        self.assertEqual(second.expect("GAME_START")["your_role"],
                         "PLAYER_2")
        carol = server.join("Carol")
        carol.expect_error("ROOM_FULL", fatal=True)
        carol.assert_closed()

    def test_connections_beyond_max_sessions_are_turned_away(self):
        server = self.make_server()
        admitted = [server.connect() for _ in range(MAX_SESSIONS)]
        extra = server.connect()
        extra.expect_error("ROOM_FULL", fatal=True)
        extra.assert_closed()
        admitted[0].send(build_connect("Alice"))
        admitted[0].expect("LOBBY_WAIT")


class MoveTests(ServerTestCase):

    def test_invalid_and_out_of_turn_moves_change_nothing(self):
        server = self.make_server()
        alice, bob = server.start_game()                # Alice moves first
        bob.send(build_move("Bob", 0, 0))
        bob.expect_error("NOT_YOUR_TURN")
        alice.assert_silent()                           # sender only
        self.play([(alice, 1, 1)], alice, bob)
        bob.send(build_move("Bob", 1, 1))
        bob.expect_error("CELL_OCCUPIED")
        bob.send(build_move("Bob", 3, 0))
        bob.expect_error("OUT_OF_BOUNDS")
        bob.send_raw(b'{"msg_type":"MOVE","player_id":"Bob",'
                     b'"payload":{"row":"0","col":1},"timestamp":1}\n')
        bob.expect_error("INVALID_FIELD")
        bob.send(build_move("Alice", 2, 0))             # impersonation
        bob.expect_error("PLAYER_ID_MISMATCH")
        bob.send_raw(b'{"msg_type":"MOVE","player_id":"Bob","pay\n')
        bob.expect_error("MALFORMED_JSON")
        bob.send_raw(b'{"msg_type":"STATE_UPDATE","player_id":"Bob",'
                     b'"timestamp":1}\n')
        bob.expect_error("UNKNOWN_MSG_TYPE")
        bob.send(build_connect("Bob"))
        bob.expect_error("UNEXPECTED_MESSAGE")
        alice.assert_silent()
        bob.send(build_move("Bob", 0, 1))               # still Bob's turn
        for client in (alice, bob):
            state = client.expect("STATE_UPDATE")
            self.assertEqual(state["move_number"], 2)
            self.assertEqual(state["current_turn"], "Alice")
            self.assertEqual(state["board"], [["-", "O", "-"],
                                              ["-", "X", "-"],
                                              ["-", "-", "-"]])

    def test_win_then_next_game_alternates_the_first_turn(self):
        server = self.make_server(next_game_delay_s=1)
        alice, bob = server.start_game()
        for over in self.win_for_alice(alice, bob):
            self.assertEqual(over["result"], "WIN")
            self.assertEqual(over["winner"], "Alice")
            self.assertEqual(over["winning_line"], [[0, 0], [0, 1], [0, 2]])
            self.assertEqual(over["scores"], {"Alice": 1, "Bob": 0})
            self.assertEqual(over["next_game_in_s"], 1)
        for client in (alice, bob):
            start = client.expect("GAME_START")
            self.assertEqual(start["game_number"], 2)
            self.assertEqual(start["first_turn"], "Bob")
            state = client.expect("STATE_UPDATE")
            self.assertEqual(state["current_turn"], "Bob")
            self.assertEqual(state["scores"], {"Alice": 1, "Bob": 0})
            self.assertEqual(state["board"], new_board())

    def test_draw(self):
        server = self.make_server()
        alice, bob = server.start_game()
        self.play([(alice, 0, 0), (bob, 0, 1), (alice, 0, 2), (bob, 1, 1),
                   (alice, 1, 0), (bob, 1, 2), (alice, 2, 1), (bob, 2, 0),
                   (alice, 2, 2)], alice, bob)
        for client in (alice, bob):
            over = client.expect("GAME_OVER")
            self.assertEqual(over["result"], "DRAW")
            self.assertIsNone(over["winner"])
            self.assertEqual(over["draws"], 1)


class DisconnectTests(ServerTestCase):

    def test_graceful_disconnect_is_a_forfeit_and_resets_the_match(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob.send(build_disconnect("Bob", "Player quit"))
        self.assert_forfeit(alice, "Bob", "DISCONNECT")
        bob.assert_closed()
        carol = server.join("Carol")
        start = alice.expect("GAME_START")
        self.assertEqual(start["your_role"], "PLAYER_1")
        self.assertEqual(start["game_number"], 1)
        self.assertEqual(start["players"]["PLAYER_2"]["player_id"], "Carol")
        self.assertEqual(alice.expect("STATE_UPDATE")["scores"],
                         {"Alice": 0, "Carol": 0})
        carol.expect("GAME_START")

    def test_closing_without_disconnect_pauses_then_forfeits(self):
        server = self.make_server(reconnect_grace_s=1)
        alice, bob = server.start_game()
        bob.close()                                     # TCP FIN
        self.assert_paused(alice, "Bob")
        self.assert_forfeit(alice, "Bob", "CONNECTION_LOST")   # after 1 s

    def test_tcp_reset_pauses_then_forfeits(self):
        server = self.make_server(reconnect_grace_s=1)
        alice, bob = server.start_game()
        bob.abort()                                     # TCP RST
        self.assert_paused(alice, "Bob")
        self.assert_forfeit(alice, "Bob", "CONNECTION_LOST")

    def test_partial_frame_at_eof_is_never_applied(self):
        server = self.make_server(reconnect_grace_s=1)
        alice, bob = server.start_game()
        self.play([(alice, 1, 1)], alice, bob)
        bob.send_raw(b'{"msg_type":"MOVE","player_id":"Bob","pay')
        bob.close()
        state = self.assert_paused(alice, "Bob")
        self.assertEqual(state["move_number"], 1)       # the move was dropped
        self.assert_forfeit(alice, "Bob", "CONNECTION_LOST")

    def test_turn_timeout_forfeits_the_silent_player(self):
        server = self.make_server(turn_timeout_s=1)
        alice, bob = server.start_game()                # Alice stays silent
        alice.expect_error("TURN_TIMEOUT", fatal=True)
        alice.assert_closed()
        self.assert_forfeit(bob, "Alice", "TIMEOUT")

    def test_leaving_between_games_is_not_a_forfeit(self):
        server = self.make_server(next_game_delay_s=1)
        alice, bob = server.start_game()
        self.win_for_alice(alice, bob)
        bob.send(build_disconnect("Bob", "Done playing"))
        lobby = alice.expect("LOBBY_WAIT")              # no GAME_OVER
        self.assertIn("Bob left the match", lobby["message"])
        alice.assert_silent(1.5)                        # next game canceled

    def test_oversized_frame_is_fatal_and_a_forfeit(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob.send_raw(b"x" * MAX_FRAME_BYTES)
        bob.expect_error("FRAME_TOO_LARGE", fatal=True)
        self.assert_forfeit(alice, "Bob", "CONNECTION_LOST")

    def test_server_shutdown_notifies_every_client(self):
        server = self.make_server()
        alice, bob = server.start_game()
        server.room.shutdown()
        for client in (alice, bob):
            client.expect_error("SERVER_SHUTDOWN", fatal=True)
            client.assert_closed()


class ReconnectTests(ServerTestCase):
    """Sprint 5: stateful disconnect and reconnect recovery."""

    def test_reconnect_resumes_board_scores_and_turn_without_loss(self):
        server = self.make_server(next_game_delay_s=1)
        alice, bob = server.start_game()
        self.win_for_alice(alice, bob)                  # scores 1-0
        for client in (alice, bob):                     # game 2: Bob first
            client.expect("GAME_START")
            client.expect("STATE_UPDATE")
        self.play([(bob, 1, 1), (alice, 0, 0), (bob, 2, 2)], alice, bob)
        alice.abort()                       # Ctrl-C: TCP reset, Alice's turn
        held = self.assert_paused(bob, "Alice")
        self.assertEqual(held["current_turn"], "Alice")
        bob.send(build_move("Bob", 0, 2))               # nobody may move
        bob.expect_error("UNEXPECTED_MESSAGE")

        alice2 = server.join("Alice")                   # same name again
        expected_board = [["X", "-", "-"], ["-", "O", "-"], ["-", "-", "O"]]
        for client, role in ((alice2, "PLAYER_1"), (bob, "PLAYER_2")):
            resume = client.expect("STATE_RESUME")
            self.assertEqual(resume["your_role"], role)
            self.assertEqual(resume["resumed_player"], "Alice")
            self.assertEqual(resume["game_number"], 2)
            self.assertEqual(resume["board"], expected_board)
            self.assertEqual(resume["move_number"], 3)
            self.assertEqual(resume["current_turn"], "Alice")
            self.assertEqual(resume["scores"], {"Alice": 1, "Bob": 0})
            self.assertEqual(resume["players"]["PLAYER_1"]["player_id"],
                             "Alice")
        self.play([(alice2, 0, 1)], alice2, bob)        # play goes on
        bob.send(build_move("Bob", 1, 0))
        for client in (alice2, bob):
            state = client.expect("STATE_UPDATE")
            self.assertEqual(state["move_number"], 5)
            self.assertEqual(state["current_turn"], "Alice")

    def test_eof_without_disconnect_also_keeps_the_game(self):
        server = self.make_server()
        alice, bob = server.start_game()
        self.play([(alice, 1, 1)], alice, bob)
        bob.close()                                     # FIN, no DISCONNECT
        self.assert_paused(alice, "Bob")
        bob2 = server.join("Bob")
        self.assertEqual(bob2.expect("STATE_RESUME")["move_number"], 1)
        self.assertEqual(alice.expect("STATE_RESUME")["current_turn"], "Bob")

    def test_only_the_dropped_player_can_take_the_seat(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob.abort()
        self.assert_paused(alice, "Bob")
        carol = server.join("Carol")
        carol.expect_error("ROOM_FULL", fatal=True)
        carol.assert_closed()
        alice.assert_silent()                           # still paused

    def test_remaining_player_quitting_abandons_the_paused_match(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob.abort()
        self.assert_paused(alice, "Bob")
        alice.send(build_disconnect("Alice", "Player quit"))
        alice.assert_closed()
        bob2 = server.join("Bob")                       # the match is gone
        bob2.expect("LOBBY_WAIT")

    def test_reconnect_with_the_token_replaces_a_stale_connection(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob2 = server.join("Bob")       # the server never saw bob's reset
        bob.assert_closed()
        self.assert_paused(alice, "Bob")
        self.assertEqual(alice.expect("STATE_RESUME")["resumed_player"],
                         "Bob")
        self.assertEqual(bob2.expect("STATE_RESUME")["your_role"],
                         "PLAYER_2")

    def test_hijack_of_a_held_seat_is_denied(self):
        """Only the dropped player's session token reclaims the seat."""
        server = self.make_server()
        alice, bob = server.start_game()
        self.play([(alice, 1, 1)], alice, bob)
        bob.abort()
        self.assert_paused(alice, "Bob")
        for token in ("token_mallory_0123456789", None):  # wrong, missing
            thief = server.join("Bob", token=token)
            thief.expect_error("RECONNECT_DENIED", fatal=True)
            thief.assert_closed()
        alice.assert_silent()                           # still paused
        bob2 = server.join("Bob")                       # the real Bob
        self.assertEqual(bob2.expect("STATE_RESUME")["move_number"], 1)
        self.assertEqual(alice.expect("STATE_RESUME")["current_turn"], "Bob")

    def test_live_seat_cannot_be_taken_without_the_token(self):
        server = self.make_server()
        alice, bob = server.start_game()
        thief = server.join("Bob", token="token_mallory_0123456789")
        thief.expect_error("ROOM_FULL", fatal=True)
        self.play([(alice, 0, 0)], alice, bob)          # game unaffected

    def test_quit_is_still_an_immediate_forfeit(self):
        server = self.make_server()
        alice, bob = server.start_game()
        bob.send(build_disconnect("Bob", "Player quit"))
        self.assert_forfeit(alice, "Bob", "DISCONNECT")


class ConcurrencyTest(ServerTestCase):

    def test_simultaneous_moves_keep_both_clients_in_sync(self):
        """Both players flood the server with moves from two threads.

        The lock must serialize them: exactly one move per turn, identical
        broadcasts (same bytes, same order) to both clients, and a board
        that only ever gains one valid symbol at a time.
        """
        server = self.make_server(turn_timeout_s=0)
        alice, bob = server.start_game()
        received = {"Alice": [], "Bob": []}
        finished = {"Alice": threading.Event(), "Bob": threading.Event()}
        deadline = time.monotonic() + 15

        def listen(client: WireClient) -> None:
            while time.monotonic() < deadline:
                line = client.recv_line(timeout=10)
                msg_type = json.loads(line)["msg_type"]
                if msg_type in ("STATE_UPDATE", "GAME_OVER"):
                    received[client.alias].append(line)
                if msg_type == "GAME_OVER":
                    finished[client.alias].set()
                    return

        def flood(client: WireClient) -> None:
            cells = [(r, c) for r in range(3) for c in range(3)]
            while (not finished[client.alias].is_set()
                   and time.monotonic() < deadline):
                for row, col in cells:
                    client.send(build_move(client.alias, row, col))
                time.sleep(0.002)

        threads = [threading.Thread(target=target, args=(client,))
                   for client in (alice, bob) for target in (listen, flood)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertTrue(all(event.is_set() for event in finished.values()))

        self.assertEqual(received["Alice"], received["Bob"])
        updates = [json.loads(line)["payload"]
                   for line in received["Alice"][:-1]]
        board = new_board()
        for number, state in enumerate(updates, start=1):
            move = state["last_move"]
            self.assertEqual(state["move_number"], number)
            self.assertEqual(move["symbol"], "X" if number % 2 else "O")
            self.assertEqual(board[move["row"]][move["col"]], "-")
            board[move["row"]][move["col"]] = move["symbol"]
            self.assertEqual(state["board"], board)
        over = json.loads(received["Alice"][-1])["payload"]
        if over["result"] == "WIN":
            symbol = "X" if over["winner"] == "Alice" else "O"
            self.assertIsNotNone(winning_line(board, symbol))
        else:
            self.assertEqual(len(updates), 9)


if __name__ == "__main__":
    unittest.main()
