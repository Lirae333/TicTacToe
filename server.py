"""Tic-Tac-Toe game server.

Usage:  python3 server.py -p <port>        (listens on 0.0.0.0:<port>)

Architecture (docs/concurrency_design.md):
  * Main thread     accept loop; starts one session thread per client
                    socket and goes straight back to accept().
  * Session thread  blocking recv() loop for one socket.  FrameReader turns
                    the byte stream into frames, and each complete frame is
                    handed to the Room (FSM spec section 5.5).
  * Timer threads   turn timeout and next-game delay (threading.Timer).
  * Room            all shared game state plus the FSM of
                    docs/fsm_specification.md (transitions T1-T21), guarded
                    by ONE threading.Lock.  Every public Room method is one
                    critical section; private _methods expect the caller to
                    hold the lock already.
"""
from __future__ import annotations

import argparse
import enum
import logging
import random
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass

from cli import UsageParser, port_number
from framing import MAX_FRAME_BYTES, FrameReader, FrameTooLarge, encode_frame
from game import in_bounds, new_board, winning_line
from protocol import (DEFAULT_PORT, EMPTY, ERROR_CODES, MAX_TEXT_LEN,
                      NEXT_GAME_DELAY_S, ROLES, SYMBOLS, TURN_TIMEOUT_S,
                      ProtocolError, build_error, build_game_over,
                      build_game_start, build_lobby_wait, build_state_update,
                      parse_frame, summarize, validate_envelope,
                      validate_payload)

BIND_ADDRESS = "0.0.0.0"      # listen on every interface
LISTEN_BACKLOG = 8            # kernel queue of not-yet-accepted connections
MAX_SESSIONS = 8              # most session threads alive at one time
RECV_BUFSIZE = 4096           # bytes per recv() call
JOIN_TIMEOUT_S = 2.0          # wait for each session thread at shutdown

logger = logging.getLogger("server")


class State(enum.Enum):
    """Game engine states (FSM spec section 1.1)."""

    INIT = "INIT"
    WAITING_FOR_PLAYERS = "WAITING_FOR_PLAYERS"
    GAME_START = "GAME_START"
    PLAYER_TURN = "PLAYER_TURN"
    EVALUATE_MOVE = "EVALUATE_MOVE"
    CHECK_WIN_DRAW = "CHECK_WIN_DRAW"
    GAME_OVER = "GAME_OVER"
    CLEANUP = "CLEANUP"


@dataclass(eq=False)
class Player:
    """A registered player.  Identity comes from the socket (B 3.4)."""

    alias: str
    role: str                 # "PLAYER_1" or "PLAYER_2"
    sock: socket.socket

    @property
    def symbol(self) -> str:
        return SYMBOLS[self.role]


class Room:
    """The single game room: shared state plus the FSM.

    Every field is guarded by self.lock (concurrency design 4.1).  Public
    methods each run as one critical section; private _methods assume the
    lock is already held and never call public methods (rule R4).
    """

    def __init__(self, turn_timeout_s: int = TURN_TIMEOUT_S,
                 next_game_delay_s: int = NEXT_GAME_DELAY_S,
                 choose_first=random.choice) -> None:
        self.lock = threading.Lock()
        self.turn_timeout_s = turn_timeout_s        # 0 turns the timer off
        self.next_game_delay_s = next_game_delay_s
        self.choose_first = choose_first            # picks game 1's opener
        self.state = State.INIT
        self.closed = False                         # set by shutdown (T21)
        # 1. Game board matrix and 2. active turn state
        self.board = new_board()
        self.current_turn = None
        self.first_turn = None
        self.move_number = 0
        self.game_number = 0                        # 0: no game this match
        self.last_move = None
        # 3. Connected clients: role -> Player and socket -> Player
        self.players = {role: None for role in ROLES}
        self.by_sock = {}
        # 4. Round scores for the current match
        self.scores = {}
        self.draws = 0
        # 5. Timers; timer_gen makes a late, stale callback harmless (R5)
        self.turn_timer = None
        self.next_game_timer = None
        self.timer_gen = 0
        # 7. Sockets whose send failed, handled once the event completes
        self.pending_departures = []
        # 8. Live sessions: socket -> (peer "ip:port", session thread)
        self.sessions = {}

    # ---- Public entry points: each one is exactly one critical section ----

    def start(self) -> None:
        """T1: the listening socket is ready, so start taking players."""
        with self.lock:
            self._transition(State.WAITING_FOR_PLAYERS, "T1",
                             "server started and listening")

    def admit(self, conn: socket.socket, peer: str,
              thread: threading.Thread) -> bool:
        """CS0 (main thread): enforce MAX_SESSIONS before a thread starts."""
        with self.lock:
            if self.closed:
                code, text = "SERVER_SHUTDOWN", "Server is shutting down."
            elif len(self.sessions) >= MAX_SESSIONS:
                code, text = "ROOM_FULL", "Server is busy. Try again later."
            else:
                self.sessions[conn] = (peer, thread)
                return True
        # Rejected.  No other thread knows this socket, so it is used here
        # without the lock (concurrency design 4.1, thread-confined).
        logger.warning("Rejected connection from %s (%s)", peer, code)
        try:
            conn.sendall(encode_frame(build_error(code, text, None, True)))
        except OSError:
            pass
        conn.close()
        return False

    def dispatch(self, sock: socket.socket, line: bytes) -> str | None:
        """CS1 (session thread): handle one complete frame from sock.

        Returns "QUIT" when the session loop should stop reading.
        """
        with self.lock:
            result = self._handle_frame(sock, line)
            self._drain_departures()
            return result

    def client_disconnected(self, sock: socket.socket, reason: str) -> None:
        """CS2 (session thread, finally block): this connection ended."""
        with self.lock:
            self._depart(sock, reason)          # no-op if already handled
            self._drain_departures()
            self.sessions.pop(sock, None)

    def on_turn_timeout(self, gen: int) -> None:
        """CS3 (timer thread): the active player did not move in time."""
        with self.lock:
            if gen != self.timer_gen or self.state is not State.PLAYER_TURN:
                return                          # stale timer: ignore (R5)
            self._turn_timeout()
            self._drain_departures()

    def on_next_game(self, gen: int) -> None:
        """CS4 (timer thread): the pause after a win or draw is over."""
        with self.lock:
            if (gen != self.timer_gen or self.state is not State.GAME_OVER
                    or None in self.players.values()):
                return
            self._transition(State.GAME_START, "T17",
                             "next-game delay elapsed")
            self._start_game()
            self._drain_departures()

    def send_fatal_error(self, sock: socket.socket, code: str) -> None:
        """CS6 (session thread): framing found a protocol violation."""
        with self.lock:
            self._fatal(sock, code,
                        f"Frame exceeds {MAX_FRAME_BYTES} bytes.", None)
            self._drain_departures()

    def alias_of(self, sock: socket.socket) -> str:
        """CS7: printable name of a connection, for log messages."""
        with self.lock:
            return self._name(sock)

    def is_closed(self) -> bool:
        """True once shutdown() has run."""
        with self.lock:
            return self.closed

    def shutdown(self) -> None:
        """CS5 (main thread): T21, tell every client, end every session."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            logger.info("FSM T21 %s -> (terminated): server shutdown",
                        self.state.value)
            self._cancel_timers()
            frame = encode_frame(build_error(
                "SERVER_SHUTDOWN", "Server is shutting down.", None, True))
            logger.info("Sending SERVER_SHUTDOWN to %d connection(s)",
                        len(self.sessions))
            for sock in list(self.sessions):
                self._send_frame(sock, frame)
                _shutdown_socket(sock)          # wakes its session thread
            self.players = {role: None for role in ROLES}
            self.by_sock.clear()
            self.pending_departures.clear()
            threads = [thread for _, thread in self.sessions.values()]
        # Join only AFTER releasing the lock: every session thread needs it
        # for client_disconnected() before it can exit (rule R4).
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=JOIN_TIMEOUT_S)

    # ---- Private helpers: the caller must already hold self.lock ----------

    def _transition(self, new_state: State, tid: str, detail: str) -> None:
        """Change FSM state and log the transition with its T-number."""
        logger.info("FSM %-3s %s -> %s: %s", tid, self.state.value,
                    new_state.value, detail)
        self.state = new_state

    def _handle_frame(self, sock: socket.socket, line: bytes) -> str | None:
        """Validate one frame in blueprint 5.2 order, then act on it."""
        if self.closed:
            return "QUIT"
        player = self.by_sock.get(sock)
        logger.debug("recv %s: %s", self._name(sock),
                     line.decode("utf-8", "replace"))
        try:
            msg = parse_frame(line)                               # step 1
            msg_type = validate_envelope(                         # steps 2-4
                msg, player.alias if player else None)
            self._check_allowed(player, msg_type)                 # step 5
            payload = validate_payload(msg)                       # step 6
        except ProtocolError as err:
            logger.info("<- %s: rejected (%s: %s)", self._name(sock),
                        err.code, err.message)
            self._send_error(sock, err.code, err.message, err.ref_msg_type)
            return None
        logger.info("<- %s: %s", self._name(sock), summarize(msg))
        if msg_type == "CONNECT":
            self._handle_connect(sock, msg["player_id"])
        elif msg_type == "MOVE":
            self._handle_move(player, payload["row"], payload["col"])
        else:                                   # DISCONNECT: graceful quit
            self._depart(sock, "DISCONNECT")
            return "QUIT"
        return None

    def _check_allowed(self, player: Player | None, msg_type: str) -> None:
        """Blueprint 5.2 step 5: is this message allowed right now? (B 6.2)"""
        if msg_type == "CONNECT" and player is not None:
            raise ProtocolError("UNEXPECTED_MESSAGE",
                                "This connection is already registered.",
                                msg_type)
        if msg_type == "MOVE" and player is None:
            raise ProtocolError("UNEXPECTED_MESSAGE",
                                "Send CONNECT before MOVE.", msg_type)
        if msg_type == "MOVE" and self.state is not State.PLAYER_TURN:
            raise ProtocolError("UNEXPECTED_MESSAGE",
                                "No game is in progress.", msg_type)

    def _handle_connect(self, sock: socket.socket, alias: str) -> None:
        """Register a new player: T2 or T3, or reject with T20."""
        p1 = self.players["PLAYER_1"]
        if p1 is not None and self.players["PLAYER_2"] is not None:   # T20
            self._fatal(sock, "ROOM_FULL", "A game is already in progress.",
                        "CONNECT")
            return
        if p1 is not None and p1.alias == alias:                      # T20
            self._send_error(sock, "NAME_TAKEN",
                             f"player_id '{alias}' is already in use.",
                             "CONNECT")
            return
        role = "PLAYER_1" if p1 is None else "PLAYER_2"
        player = Player(alias, role, sock)
        self.players[role] = player
        self.by_sock[sock] = player
        if role == "PLAYER_1":                                        # T2
            self._transition(State.WAITING_FOR_PLAYERS, "T2",
                             f"{alias} registered as PLAYER_1 (X)")
            self._send(sock, build_lobby_wait("Waiting for an opponent..."))
        else:                                                         # T3
            self._transition(State.GAME_START, "T3",
                             f"{alias} registered as PLAYER_2 (O)")
            self._start_game()

    def _start_game(self) -> None:
        """GAME_START entry actions, then T5 (FSM spec section 3.3)."""
        p1, p2 = self.players["PLAYER_1"], self.players["PLAYER_2"]
        if self.game_number == 0:               # first game of a new match
            self.game_number = 1
            self.first_turn = self.choose_first([p1.alias, p2.alias])
            self.scores = {p1.alias: 0, p2.alias: 0}
            self.draws = 0
        else:                                   # alternate who moves first
            self.game_number += 1
            self.first_turn = (p2.alias if self.first_turn == p1.alias
                               else p1.alias)
        self.board = new_board()
        self.move_number = 0
        self.current_turn = self.first_turn
        self.last_move = None
        for player in (p1, p2):                 # role differs per recipient
            self._send(player.sock, build_game_start(
                self.game_number, player.role, p1.alias, p2.alias,
                self.first_turn, self.turn_timeout_s))
        self._broadcast(self._state_update())
        self._start_turn_timer()
        self._transition(State.PLAYER_TURN, "T5",
                         f"game {self.game_number} started, "
                         f"{self.first_turn} moves first")

    def _handle_move(self, player: Player, row: int, col: int) -> None:
        """EVALUATE_MOVE: T6, then T7 (rejected) or T8 (accepted).

        The turn check and the board write happen in the same critical
        section, so no other thread can change the turn in between.
        """
        self._transition(State.EVALUATE_MOVE, "T6",
                         f"{player.alias} plays ({row},{col})")
        if player.alias != self.current_turn:                  # step 7
            error = ("NOT_YOUR_TURN", f"It is {self.current_turn}'s turn.")
        elif not in_bounds(row, col):                          # step 8
            error = ("OUT_OF_BOUNDS", "row and col must be 0, 1, or 2.")
        elif self.board[row][col] != EMPTY:                    # step 9
            error = ("CELL_OCCUPIED", f"Cell ({row},{col}) is already taken.")
        else:
            error = None
        if error is not None:                                  # T7
            self._send_error(player.sock, error[0], error[1], "MOVE")
            self._transition(State.PLAYER_TURN, "T7",
                             f"move rejected with {error[0]}")
            return
        self.board[row][col] = player.symbol                   # T8
        self.move_number += 1
        self.last_move = {"player_id": player.alias, "symbol": player.symbol,
                          "row": row, "col": col}
        self._transition(State.CHECK_WIN_DRAW, "T8",
                         f"{player.symbol} placed at ({row},{col})")
        self._check_win_draw(player)

    def _check_win_draw(self, player: Player) -> None:
        """CHECK_WIN_DRAW: a win (T10) is checked before a draw (T11)."""
        line = winning_line(self.board, player.symbol)
        if line is not None:                                   # T10
            self.scores[player.alias] += 1
            self._transition(State.GAME_OVER, "T10",
                             f"{player.alias} wins game {self.game_number}")
            self._enter_game_over("WIN", player.alias, line, None)
        elif self.move_number == 9:                            # T11
            self.draws += 1
            self._transition(State.GAME_OVER, "T11",
                             f"game {self.game_number} is a draw")
            self._enter_game_over("DRAW", None, None, None)
        else:                                                  # T9
            self.current_turn = self._opponent(player).alias
            self._transition(State.PLAYER_TURN, "T9",
                             f"turn passes to {self.current_turn}")
            self._start_turn_timer()
            self._broadcast(self._state_update())

    def _enter_game_over(self, result: str, winner: str | None,
                         line: list | None, reason: str | None,
                         departed: str | None = None) -> None:
        """GAME_OVER entry actions: T14 (forfeit) or T15 (win or draw)."""
        self._cancel_timers()
        if result == "FORFEIT":                                # T14
            survivor = self._remaining_player()
            if survivor is not None:
                self._send(survivor.sock, build_game_over(
                    result, winner, None, reason, self.scores, self.draws,
                    None))
            self._transition(State.CLEANUP, "T14", "forfeit ends the match")
            self._cleanup(departed)
            return
        self.current_turn = None                               # T15
        self._broadcast(self._state_update())
        self._broadcast(build_game_over(result, winner, line, None,
                                        self.scores, self.draws,
                                        self.next_game_delay_s))
        self._start_next_game_timer()

    def _depart(self, sock: socket.socket, reason: str) -> None:
        """CLIENT_DISCONNECTED(P, reason): T4, T12, or T16."""
        player = self.by_sock.pop(sock, None)
        if player is None:
            return                      # never registered, or already gone
        self.players[player.role] = None
        if self.state is State.PLAYER_TURN:                    # T12
            self._transition(State.GAME_OVER, "T12",
                             f"{player.alias} left mid-game ({reason})")
            self._forfeit(player, reason)
        elif self.state is State.GAME_OVER:                    # T16
            self._cancel_timers()
            self._transition(State.CLEANUP, "T16",
                             f"{player.alias} left between games ({reason})")
            self._cleanup(player.alias)
        else:                                                  # T4
            self._transition(State.WAITING_FOR_PLAYERS, "T4",
                             f"{player.alias} left the lobby ({reason})")

    def _turn_timeout(self) -> None:
        """T13: the silent active player gets a fatal ERROR and forfeits."""
        loser = next(p for p in self.players.values()
                     if p is not None and p.alias == self.current_turn)
        self._fatal(loser.sock, "TURN_TIMEOUT",
                    f"No move received within {self.turn_timeout_s} s. "
                    "You forfeit.", None)
        self.by_sock.pop(loser.sock, None)
        self.players[loser.role] = None
        self._transition(State.GAME_OVER, "T13",
                         f"{loser.alias} did not move within "
                         f"{self.turn_timeout_s} s")
        self._forfeit(loser, "TIMEOUT")

    def _forfeit(self, loser: Player, reason: str) -> None:
        """The remaining player wins by forfeit (after T12 or T13)."""
        winner = self._remaining_player()
        if winner is None:              # both left at once: nobody to notify
            self._transition(State.CLEANUP, "T14", "no players remain")
            self._cleanup(loser.alias)
            return
        self.scores[winner.alias] = self.scores.get(winner.alias, 0) + 1
        self._enter_game_over("FORFEIT", winner.alias, None, reason,
                              departed=loser.alias)

    def _cleanup(self, departed: str | None) -> None:
        """CLEANUP: reset the match; T18 (one player left) or T19 (none)."""
        survivor = self._remaining_player()
        self._reset_match()
        if survivor is None:                                   # T19
            self.players = {role: None for role in ROLES}
            self._transition(State.WAITING_FOR_PLAYERS, "T19",
                             "room is empty")
            return
        survivor.role = "PLAYER_1"                             # T18
        self.players = {"PLAYER_1": survivor, "PLAYER_2": None}
        self._transition(State.WAITING_FOR_PLAYERS, "T18",
                         f"{survivor.alias} is back in the lobby as "
                         "PLAYER_1 (X)")
        self._send(survivor.sock, build_lobby_wait(
            f"{departed} left the match. Waiting for a new opponent..."))

    def _reset_match(self) -> None:
        """Forget the finished match: board, turn, and scores."""
        self.board = new_board()
        self.current_turn = None
        self.first_turn = None
        self.move_number = 0
        self.game_number = 0
        self.last_move = None
        self.scores = {}
        self.draws = 0

    # ---- Timers (rule R5: callbacks carry the generation they started in)

    def _start_turn_timer(self) -> None:
        self._cancel_timers()
        if self.turn_timeout_s > 0:
            self.turn_timer = self._new_timer(
                self.turn_timeout_s, self.on_turn_timeout, "turn-timer")

    def _start_next_game_timer(self) -> None:
        self._cancel_timers()
        self.next_game_timer = self._new_timer(
            self.next_game_delay_s, self.on_next_game, "next-game-timer")

    def _new_timer(self, delay: float, callback,
                   name: str) -> threading.Timer:
        timer = threading.Timer(delay, callback, args=(self.timer_gen,))
        timer.name = name
        timer.daemon = True
        timer.start()                   # start() and cancel() never block
        return timer

    def _cancel_timers(self) -> None:
        self.timer_gen += 1             # a callback already running is stale
        for timer in (self.turn_timer, self.next_game_timer):
            if timer is not None:
                timer.cancel()
        self.turn_timer = self.next_game_timer = None

    # ---- Sending (rule R3: only while holding the lock) -------------------

    def _state_update(self) -> dict:
        return build_state_update(self.board, self.current_turn,
                                  self.move_number, self.last_move,
                                  self.scores, self.draws)

    def _send(self, sock: socket.socket, msg: dict) -> None:
        """Send one message to one client."""
        logger.info("-> %s: %s", self._name(sock), summarize(msg))
        self._send_frame(sock, encode_frame(msg))

    def _broadcast(self, msg: dict) -> None:
        """Send the SAME bytes to every registered player (rule R7)."""
        frame = encode_frame(msg)               # serialize exactly once
        targets = [self.players[role] for role in ROLES
                   if self.players[role] is not None]
        logger.info("-> %s: %s", ", ".join(p.alias for p in targets),
                    summarize(msg))
        for player in targets:                  # fixed order: P1 then P2
            self._send_frame(player.sock, frame)

    def _send_frame(self, sock: socket.socket, frame: bytes) -> None:
        """sendall(); a failed send is handled after the current event."""
        logger.debug("send %s: %s", self._name(sock),
                     frame[:-1].decode("utf-8", "replace"))
        try:
            sock.sendall(frame)
        except OSError as err:          # RST, EPIPE, ETIMEDOUT (FSM 5.3)
            logger.warning("Send to %s failed: %r", self._name(sock), err)
            if sock not in self.pending_departures:
                self.pending_departures.append(sock)

    def _send_error(self, sock: socket.socket, code: str, message: str,
                    ref_msg_type: str | None) -> None:
        self._send(sock, build_error(code, message[:MAX_TEXT_LEN],
                                     ref_msg_type, ERROR_CODES[code]))

    def _fatal(self, sock: socket.socket, code: str, message: str,
               ref_msg_type: str | None) -> None:
        """Fatal ERROR, then FIN; this also wakes the session's recv()."""
        self._send_error(sock, code, message, ref_msg_type)
        _shutdown_socket(sock)

    def _drain_departures(self) -> None:
        """Handle clients whose send failed during this event (FSM 6)."""
        while self.pending_departures:          # a departure may add more
            sock = self.pending_departures.pop(0)
            self._depart(sock, "CONNECTION_LOST")
            _shutdown_socket(sock)

    # ---- Lookups ------------------------------------------------------------

    def _name(self, sock: socket.socket) -> str:
        player = self.by_sock.get(sock)
        if player is not None:
            return player.alias
        session = self.sessions.get(sock)
        return session[0] if session is not None else "unknown peer"

    def _remaining_player(self) -> Player | None:
        return next((p for p in self.players.values() if p is not None),
                    None)

    def _opponent(self, player: Player) -> Player:
        other = "PLAYER_2" if player.role == "PLAYER_1" else "PLAYER_1"
        return self.players[other]


def _shutdown_socket(sock: socket.socket) -> None:
    """shutdown(SHUT_RDWR): FIN to the peer, wake our own blocked recv()."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass                            # already closed or reset by the peer


def client_session(sock: socket.socket, room: Room) -> None:
    """Session thread: the socket lifecycle of one client (FSM spec 5.4).

    This is the only code that calls recv() or close() on this socket.
    """
    reader = FrameReader()
    reason = "CONNECTION_LOST"            # default for EOF, RST, and errors
    try:
        while True:
            data = sock.recv(RECV_BUFSIZE)
            if not data:                  # EOF rule: b"" means peer sent FIN
                logger.info("EOF from %s", room.alias_of(sock))
                break                     # never loop again on b"" (100% CPU)
            for line in reader.feed(data):     # 0, 1, or many frames
                if room.dispatch(sock, line) == "QUIT":
                    reason = "DISCONNECT"
                    return
    except FrameTooLarge:
        room.send_fatal_error(sock, "FRAME_TOO_LARGE")
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError,
            TimeoutError) as err:
        logger.warning("Connection to %s lost abruptly: %r",
                       room.alias_of(sock), err)
    except OSError as err:                # any other socket-level failure
        logger.warning("Socket error from %s: %r", room.alias_of(sock), err)
    except Exception:                     # a bug must not kill the server
        logger.exception("Unexpected error in session for %s",
                         room.alias_of(sock))
    finally:
        room.client_disconnected(sock, reason)   # no-op if already handled
        sock.close()


def create_listener(port: int, host: str = BIND_ADDRESS) -> socket.socket:
    """Create the listening TCP socket (AF_INET, SOCK_STREAM)."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((host, port))
        listener.listen(LISTEN_BACKLOG)
    except OSError:
        listener.close()
        raise
    return listener


def accept_loop(listener: socket.socket, room: Room) -> None:
    """Main thread: accept clients and start one session thread each."""
    while True:
        try:
            conn, addr = listener.accept()  # the only blocking call here
        except OSError as err:
            if listener.fileno() == -1 or room.is_closed():
                break                       # the listener was closed
            # A transient failure (e.g. a client reset before accept(), or
            # too many open files) must not stop the server.
            logger.warning("accept() failed: %r", err)
            time.sleep(0.1)
            continue
        if room.is_closed():
            conn.close()
            break
        peer = f"{addr[0]}:{addr[1]}"
        try:                                # small frames: send right away
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:                     # peer already reset: drop it
            conn.close()
            continue
        thread = threading.Thread(target=client_session, args=(conn, room),
                                  name=f"session-{peer}", daemon=True)
        if room.admit(conn, peer, thread):  # CS0
            logger.info("Accepted connection from %s (thread %s)", peer,
                        thread.name)
            thread.start()                  # then straight back to accept()


def serve(port: int) -> int:
    """Run the server until Ctrl-C or SIGTERM.  Returns the exit status."""
    room = Room()
    try:
        listener = create_listener(port)
    except OSError as err:
        logger.error("Cannot listen on %s:%d: %s", BIND_ADDRESS, port,
                     err.strerror or err)
        return 1
    logger.info("Tic-Tac-Toe server listening on %s:%d (TCP). "
                "Press Ctrl-C to stop.", BIND_ADDRESS, port)
    room.start()
    try:
        accept_loop(listener, room)
    except KeyboardInterrupt:
        logger.info("Ctrl-C received")
    finally:
        room.shutdown()
        listener.close()
    logger.info("Server stopped.")
    return 0


def parse_args(argv: list[str] | None = None):
    """Parse -h and -p (Sprint 3 CLI requirements)."""
    parser = UsageParser(
        prog="server.py",
        description="Tic-Tac-Toe game server. Listens on all interfaces "
                    f"({BIND_ADDRESS}) and hosts one two-player game room.",
        epilog=f"example:\n  python3 server.py -p {DEFAULT_PORT}",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-p", "--port", type=port_number, required=True,
                        metavar="PORT",
                        help="TCP port to listen on (1024-65535)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="also log every raw JSON frame sent and "
                             "received")
    return parser.parse_args(argv)


def _raise_keyboard_interrupt(signum, frame) -> None:
    """SIGTERM handler: shut down the same way as Ctrl-C."""
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(threadName)s] %(levelname)s %(message)s",
        datefmt="%H:%M:%S", stream=sys.stdout)
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    return serve(args.port)


if __name__ == "__main__":
    sys.exit(main())
