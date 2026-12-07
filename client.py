"""Tic-Tac-Toe command-line client.

Usage:  python3 client.py -i <server_hostname_or_ip> -p <port>

1. The server hostname is resolved through DNS (socket.gethostbyname).  If
   it cannot be resolved, the client prints a clear message and exits with
   status 1 instead of crashing with a traceback.
2. A TCP socket (AF_INET, SOCK_STREAM) connects to the server, and the
   player registers with CONNECT (protocol blueprint section 4.1).
3. The main thread receives frames and draws the game.  A daemon input
   thread reads the player's commands and sends MOVE or DISCONNECT.

The board on screen is always the board from the latest STATE_UPDATE or
STATE_RESUME.  The client never changes it on its own; the server is the
authority.

Leaving (Sprint 5):
  * 'quit' sends DISCONNECT: a graceful exit, and the opponent wins.
  * Ctrl-C aborts the connection with a TCP reset (no DISCONNECT), the same
    as a crash or a network drop.  The server holds the game for
    RECONNECT_GRACE_S seconds; running the client again with the same name
    rejoins the game where it stopped (STATE_RESUME).

Reconnects are authenticated.  The first time a name is used with a server,
the client creates a random secret session token and saves it in
SESSION_FILE (readable only by the user).  Every CONNECT carries it, and the
server gives a held seat back only to a CONNECT with the same token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import struct
import sys
import threading

from cli import UsageParser, hostname, port_number
from framing import FrameReader, FrameTooLarge, encode_frame
from protocol import (DEFAULT_PORT, EMPTY, RECONNECT_GRACE_S, ROLES,
                      ProtocolError, build_connect, build_disconnect,
                      build_move, is_valid_alias, is_valid_token,
                      parse_frame, validate_server_message)

SESSION_FILE = (os.environ.get("TICTACTOE_SESSION_FILE")
                or os.path.join(os.path.expanduser("~"),
                                ".tictactoe_session.json"))
CONNECT_TIMEOUT_S = 10      # give up on connect() after this long
CLOSE_TIMEOUT_S = 2         # after quitting, wait this long for the FIN
RECV_BUFSIZE = 4096
QUIT_WORDS = ("quit", "exit", "q")
HELP_WORDS = ("help", "h", "?")
MOVE_RE = re.compile(r"\s*(-?\d{1,3})\s*[,\s]\s*(-?\d{1,3})\s*")

HELP_TEXT = f"""\
Commands:
  row col   place your symbol, e.g. '1 2' = row 1, column 2 (0-2)
  board     show the board again
  help      show this help
  quit      leave the game (your opponent wins if a game is running)
  Ctrl-C    drop the connection; run the client again with the same name
            within {RECONNECT_GRACE_S} s to rejoin your game"""

FORFEIT_TEXT = {
    "DISCONNECT": "they quit",
    "CONNECTION_LOST": "their connection was lost",
    "TIMEOUT": "their turn timed out",
}

_print_lock = threading.Lock()


def say(*lines: str) -> None:
    """Print whole lines at once from either thread, then flush."""
    with _print_lock:
        print("\n".join(lines), flush=True)


# ---- Command line, DNS resolution, and connecting -------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse -h, -i, and -p (Sprint 3 CLI requirements)."""
    parser = UsageParser(
        prog="client.py",
        description="Tic-Tac-Toe client. Connects to a game server over "
                    "TCP.",
        epilog="examples:\n"
               f"  python3 client.py -i server.lira.edu -p {DEFAULT_PORT}\n"
               f"  python3 client.py -i localhost -p {DEFAULT_PORT}",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", dest="host", type=hostname, required=True,
                        metavar="SERVER_HOSTNAME_OR_IP",
                        help="server DNS hostname or IPv4 address")
    parser.add_argument("-p", "--port", type=port_number, required=True,
                        metavar="PORT", help="server TCP port (1024-65535)")
    return parser.parse_args(argv)


def resolve_server(host: str) -> str:
    """Resolve the server hostname to an IPv4 address through DNS.

    An unknown name, or an unreachable DNS server, raises socket.gaierror.
    The client then explains the problem and exits with status 1.
    """
    try:
        return socket.gethostbyname(host)
    except socket.gaierror:
        print(f"[ERROR] Unable to resolve DNS hostname '{host}'.")
        print("Please check your Cisco router DNS configuration "
              "('ip dns server' / 'ip host') or verify domain spelling.")
        sys.exit(1)
    except UnicodeError:            # e.g. a label longer than 63 characters
        print(f"[ERROR] '{host}' is not a valid hostname.")
        sys.exit(1)


def connect_to_server(host: str, ip: str, port: int) -> socket.socket:
    """Open the TCP connection; exit with status 1 if that fails."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(CONNECT_TIMEOUT_S)
    try:
        sock.connect((ip, port))
    except ConnectionRefusedError:
        problem = "connection refused. Is the server running?"
    except (socket.timeout, TimeoutError):
        problem = f"no answer within {CONNECT_TIMEOUT_S} s."
    except OSError as err:
        problem = str(err.strerror or err)
    else:
        sock.settimeout(None)       # blocking mode for the game session
        return sock
    sock.close()
    print(f"[ERROR] Could not connect to {host} ({ip}) port {port}: "
          f"{problem}")
    sys.exit(1)


# ---- Display helpers --------------------------------------------------------

def role_label(role: str) -> str:
    """'PLAYER_1' -> 'Player 1'."""
    return role.replace("PLAYER_", "Player ")


def other_role(role: str) -> str:
    return "PLAYER_2" if role == "PLAYER_1" else "PLAYER_1"


def render_board(board: list[list[str]]) -> str:
    """The board as text, with row and column numbers for typing moves."""
    lines = ["     0   1   2"]
    for r, row in enumerate(board):
        cells = [" " if cell == EMPTY else cell for cell in row]
        lines.append(f"  {r}  " + " | ".join(cells))
        if r < 2:
            lines.append("    ---+---+---")
    return "\n".join(lines)


def parse_move(text: str) -> tuple[int, int] | None:
    """'1 2' or '1,2' -> (1, 2); None if the text is not a move.

    The range is checked by the server, which is the authority.
    """
    match = MOVE_RE.fullmatch(text)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def prompt_alias() -> str | None:
    """Ask for a player name until it is valid (blueprint section 2.5).

    The name is checked BEFORE it is sent, so a newline or space typed by
    the user can never reach the wire.  Returns None if the user quits.
    """
    while True:
        try:
            alias = input("Enter your player name: ").strip()
        except EOFError:
            return None
        if alias.lower() in QUIT_WORDS:
            return None
        if is_valid_alias(alias):
            return alias
        say("Names are 1-16 characters: letters, digits, '_' or '-' "
            "(no spaces).")


def session_token(server: str, alias: str) -> str:
    """The secret session token for alias on server, created on first use.

    Tokens are kept in SESSION_FILE (mode 0600), keyed by "ip:port/alias", so
    a client started again after a crash presents the same token.  If the
    file cannot be written the token still works for this run.
    """
    key = f"{server}/{alias}"
    try:
        with open(SESSION_FILE, encoding="utf-8") as handle:
            tokens = json.load(handle)
    except (OSError, ValueError):
        tokens = {}
    if not isinstance(tokens, dict):
        tokens = {}
    token = tokens.get(key)
    if is_valid_token(token):
        return token
    token = secrets.token_hex(16)               # 128 random bits
    tokens[key] = token
    try:
        fd = os.open(SESSION_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(tokens, handle)
    except OSError:
        pass
    return token


# ---- Game session -----------------------------------------------------------

class SessionEnded(Exception):
    """Leave the receive loop with this process exit status."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class GameView:
    """The client's copy of the game, rebuilt from server messages.

    Shared by the main thread (writes) and the input thread (reads), so
    every access holds self.lock.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.alias = None           # our registered player_id
        self.role = None            # "PLAYER_1" or "PLAYER_2"
        self.players = {}           # role -> {"player_id", "symbol"}
        # CONNECTING, LOBBY, PLAYING, PAUSED (opponent dropped), GAME_OVER
        self.phase = "CONNECTING"
        self.board = [[EMPTY] * 3 for _ in range(3)]
        self.current_turn = None
        self.scores = {}
        self.draws = 0
        self.move_pending = False   # MOVE sent, no reply from server yet


class GameClient:
    """One connection: registration, drawing the game, and player input."""

    def __init__(self, sock: socket.socket, server: str = "local") -> None:
        self.sock = sock
        self.server = server        # "ip:port", the key for session tokens
        self.reader = FrameReader()
        self.inbox = []             # decoded messages; main thread only
        self.send_lock = threading.Lock()
        self.view = GameView()
        self.quitting = threading.Event()

    def run(self) -> int:
        """Play until the session ends; return the process exit status."""
        try:
            if not self.register():
                self.leave(None)
                self.wait_for_close()
                say("Goodbye!")
                return 0
            threading.Thread(target=self.input_loop, name="input",
                             daemon=True).start()
            while True:                         # receive loop (main thread)
                self.handle(self.next_message())
        except SessionEnded as end:
            return end.code
        except KeyboardInterrupt:               # abrupt exit: no DISCONNECT
            self.abort()
            with self.view.lock:
                in_game = self.view.phase in ("PLAYING", "PAUSED")
            if in_game:
                say("", "[Ctrl-C] Connection dropped abruptly (TCP reset).",
                    "Your game is held on the server. Run the client again "
                    f"with the same name within {RECONNECT_GRACE_S} s to "
                    "rejoin it.")
            else:
                say("", "[Ctrl-C] Connection closed. Goodbye!")
            return 130
        except FrameTooLarge:
            say("[ERROR] The server sent an oversized frame. Disconnecting.")
            return 1
        except OSError:                         # EOF, RST, or socket error
            if self.quitting.is_set():
                say("You left the game. Goodbye!")
                return 0
            say("", "[ERROR] The connection to the server was lost.",
                "If the server is still running, run the client again with "
                f"the same name within {RECONNECT_GRACE_S} s to rejoin.")
            return 1
        finally:
            self.sock.close()

    # ---- Network I/O -------------------------------------------------------

    def send(self, msg: dict) -> None:
        """Send one frame; both threads send, so sends are serialized."""
        with self.send_lock:
            try:
                self.sock.sendall(encode_frame(msg))
            except OSError:
                pass                # the receive loop reports the failure

    def next_message(self) -> dict:
        """Block until the next valid server message arrives.

        FrameReader handles fragmentation and coalescing, so a recv() may
        produce no message, one, or several.  Raises ConnectionError when
        the server closes the connection (recv() returned b"").
        """
        while not self.inbox:
            data = self.sock.recv(RECV_BUFSIZE)
            if not data:                        # EOF rule: never loop on b""
                raise ConnectionError("server closed the connection")
            for line in self.reader.feed(data):
                try:
                    msg = parse_frame(line)
                    validate_server_message(msg)
                except ProtocolError as err:    # log and ignore (B 3.4)
                    say(f"[warning] Ignored an invalid message from the "
                        f"server ({err.code}: {err.message})")
                    continue
                self.inbox.append(msg)
        return self.inbox.pop(0)

    def register(self) -> bool:
        """Ask for a name and send CONNECT until the server accepts it."""
        while True:
            alias = prompt_alias()
            if alias is None:
                return False
            self.send(build_connect(alias, session_token(self.server, alias)))
            while True:                         # wait for the server's reply
                msg = self.next_message()
                msg_type, payload = msg["msg_type"], msg["payload"]
                if msg_type in ("LOBBY_WAIT", "GAME_START", "STATE_RESUME"):
                    with self.view.lock:
                        self.view.alias = alias
                    self.inbox.insert(0, msg)   # drawn by the receive loop
                    if msg_type == "STATE_RESUME":
                        say(f"Reconnected to the server as '{alias}'.")
                    else:
                        say(f"Registered with the server as '{alias}'.")
                    return True
                if msg_type == "ERROR":         # NAME_TAKEN, INVALID_NAME...
                    say(f"[Server] {payload['code']}: {payload['message']}")
                    if payload["fatal"]:
                        raise SessionEnded(1)
                    break                       # ask for another name

    def leave(self, reason: str | None) -> None:
        """Graceful quit (blueprint 7.3): DISCONNECT, then send our FIN."""
        self.quitting.set()
        with self.view.lock:
            alias = self.view.alias
        if alias is not None:
            self.send(build_disconnect(alias, reason))
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def wait_for_close(self) -> None:
        """Read until the server closes (at most CLOSE_TIMEOUT_S).

        Closing while unread data is queued would make the kernel send a
        reset, which could destroy the DISCONNECT before the server reads
        it.  Only the main thread calls this.
        """
        self.sock.settimeout(CLOSE_TIMEOUT_S)
        try:
            while self.sock.recv(RECV_BUFSIZE):
                pass
        except OSError:
            pass

    def abort(self) -> None:
        """Ctrl-C: make close() send a TCP reset instead of a FIN.

        SO_LINGER with a zero timeout discards anything unsent and resets
        the connection, exactly like a crashed program.  The server sees
        ConnectionResetError and keeps the game for a reconnect.
        """
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                 struct.pack("ii", 1, 0))
        except OSError:
            pass

    # ---- Drawing server messages (main thread) ----------------------------

    def handle(self, msg: dict) -> None:
        handlers = {
            "LOBBY_WAIT": self.on_lobby_wait,
            "GAME_START": self.on_game_start,
            "STATE_UPDATE": self.on_state_update,
            "STATE_RESUME": self.on_state_resume,
            "ERROR": self.on_error,
            "GAME_OVER": self.on_game_over,
        }
        handlers[msg["msg_type"]](msg["payload"])

    def on_lobby_wait(self, p: dict) -> None:
        with self.view.lock:
            self.view.phase = "LOBBY"
            self.view.role = "PLAYER_1"     # the waiting player is Player 1
            self.view.players = {}
        say("", f"[Lobby] {p['message']}",
            "You are Player 1 (X). Waiting for Player 2 to connect...")

    def on_game_start(self, p: dict) -> None:
        with self.view.lock:
            v = self.view
            v.phase = "PLAYING"
            v.role = p["your_role"]
            v.players = p["players"]
            v.board = [[EMPTY] * 3 for _ in range(3)]
            v.current_turn = p["first_turn"]
            v.move_pending = False
            role = v.role
            me, them = v.players[role], v.players[other_role(role)]
        limit = (f" Time limit: {p['turn_timeout_s']} s per move."
                 if p["turn_timeout_s"] > 0 else "")
        say("", "=" * 52,
            f" GAME {p['game_number']}: {me['player_id']} ({me['symbol']}) "
            f"vs {them['player_id']} ({them['symbol']})",
            f" You are {role_label(role)} ({me['symbol']}). "
            f"{p['first_turn']} moves first.{limit}",
            "=" * 52)

    def on_state_update(self, p: dict) -> None:
        if p.get("waiting_for") is not None:    # opponent dropped: paused
            self.on_paused(p)
            return
        with self.view.lock:
            v = self.view
            v.board = p["board"]
            v.current_turn = p["current_turn"]
            v.scores = p["scores"]
            v.draws = p["draws"]
            v.move_pending = False
            lines = [""]
            last = p["last_move"]
            if last is not None:
                who = ("You" if last["player_id"] == v.alias
                       else last["player_id"])
                lines.append(f"{who} played {last['symbol']} at row "
                             f"{last['row']}, col {last['col']}.")
            lines += [render_board(v.board), self.score_line()]
            if v.current_turn is not None:
                lines.append(self.turn_status())
        say(*lines)

    def on_paused(self, p: dict) -> None:
        """STATE_UPDATE with waiting_for: the opponent's connection dropped."""
        with self.view.lock:
            v = self.view
            v.phase = "PAUSED"
            v.board = p["board"]
            v.current_turn = p["current_turn"]
            v.scores = p["scores"]
            v.draws = p["draws"]
            v.move_pending = False
            lines = ["", f"[Paused] {p['message']}",
                     f"The game is on hold for up to {p['reconnect_in_s']} s "
                     f"while {p['waiting_for']} reconnects. Nothing is lost:",
                     render_board(v.board), self.score_line()]
        say(*lines)

    def on_state_resume(self, p: dict) -> None:
        """STATE_RESUME: a dropped player is back; redraw the whole game."""
        with self.view.lock:
            v = self.view
            v.phase = "PLAYING"
            v.role = p["your_role"]
            v.players = p["players"]
            v.board = p["board"]
            v.current_turn = p["current_turn"]
            v.scores = p["scores"]
            v.draws = p["draws"]
            v.move_pending = False
            me = v.players[v.role]
            them = v.players[other_role(v.role)]
            who = ("You are" if p["resumed_player"] == v.alias
                   else f"{p['resumed_player']} is")
            lines = ["", "=" * 52,
                     f" GAME {p['game_number']} RESUMED: {who} back. "
                     f"{me['player_id']} ({me['symbol']}) vs "
                     f"{them['player_id']} ({them['symbol']})",
                     f" Move {p['move_number']}; the board, scores, and turn "
                     "were kept by the server.",
                     "=" * 52, render_board(v.board), self.score_line()]
            if v.current_turn is not None:
                lines.append(self.turn_status())
        say(*lines)

    def on_error(self, p: dict) -> None:
        say(f"[Server] {p['code']}: {p['message']}")
        if p["fatal"]:
            say("The server ended the connection.")
            raise SessionEnded(1)
        with self.view.lock:
            self.view.move_pending = False
            status = (self.turn_status() if self.view.phase == "PLAYING"
                      and self.view.current_turn is not None else None)
        if status is not None:
            say(status)

    def on_game_over(self, p: dict) -> None:
        with self.view.lock:
            v = self.view
            v.phase = "GAME_OVER"
            v.current_turn = None
            v.scores = p["scores"]
            v.draws = p["draws"]
            v.move_pending = False
            winner = p["winner"]
            if p["result"] == "DRAW":
                headline = "It's a draw!"
            elif p["result"] == "FORFEIT" and winner == v.alias:
                headline = (f"Your opponent left "
                            f"({FORFEIT_TEXT[p['forfeit_reason']]}). "
                            "You win by forfeit!")
            elif winner == v.alias:
                headline = "You win!"
            else:
                headline = f"{winner} wins."
            lines = ["", "*" * 52, f" GAME OVER: {headline}"]
            if p["winning_line"] is not None:
                cells = "  ".join(f"({r},{c})" for r, c in p["winning_line"])
                lines.append(f" Winning line: {cells}")
            lines += [" " + self.score_line(), "*" * 52]
        if p["next_game_in_s"] is not None:
            lines.append(f"Next game starts in {p['next_game_in_s']} s. "
                         "Type 'quit' to leave.")
        else:
            lines.append("Returning to the lobby...")
        say(*lines)

    # The two helpers below read the view: the caller holds view.lock.

    def score_line(self) -> str:
        v = self.view
        parts = []
        for role in ROLES:
            info = v.players.get(role)
            if info is not None:
                name = info["player_id"]
                parts.append(f"{name} ({info['symbol']}) "
                             f"{v.scores.get(name, 0)}")
        parts.append(f"Draws {v.draws}")
        return "Score: " + " | ".join(parts)

    def turn_status(self) -> str:
        v = self.view
        if v.current_turn == v.alias:
            symbol = v.players[v.role]["symbol"]
            return (f">> Your turn! You are {symbol}. Enter row and column "
                    "(0-2), e.g. '1 2', or 'quit':")
        role = other_role(v.role)
        them = v.players[role]
        return (f"Waiting for {them['player_id']} ({role_label(role)}, "
                f"{them['symbol']}) to move...")

    # ---- Player input (input thread) ---------------------------------------

    def input_loop(self) -> None:
        """Read commands from the keyboard; send MOVE or DISCONNECT."""
        while True:
            try:
                line = input()
            except (EOFError, OSError):         # stdin closed (Ctrl-D)
                line = "quit"
            command = line.strip().lower()
            if not command:
                continue
            if command in QUIT_WORDS:
                say("Leaving the game...")
                self.leave("Player quit")
                return
            if command in HELP_WORDS:
                say(HELP_TEXT)
                continue
            if command == "board":
                with self.view.lock:
                    text = [render_board(self.view.board), self.score_line()]
                say(*text)
                continue
            move = parse_move(command)
            if move is None:
                say("Type your move as 'row col' with values 0-2 "
                    "(e.g. '1 2'), or 'help'.")
                continue
            with self.view.lock:
                problem = self.move_problem()
                if problem is None:
                    self.view.move_pending = True
                alias = self.view.alias
            if problem is not None:
                say(problem)
            else:
                self.send(build_move(alias, *move))

    def move_problem(self) -> str | None:
        """Why a move cannot be sent now (caller holds view.lock)."""
        v = self.view
        if v.phase == "PAUSED":
            return ("The game is paused until your opponent reconnects. "
                    "Please wait...")
        if v.phase != "PLAYING" or v.current_turn is None:
            return "No game is in progress right now."
        if v.move_pending:
            return "Your move was sent; waiting for the server..."
        if v.current_turn != v.alias:
            return f"It's not your turn. Waiting for {v.current_turn}..."
        return None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    server_ip = resolve_server(args.host)       # exits 1 if DNS fails
    if server_ip == args.host:                  # an IP address: no lookup
        say(f"Server address: {server_ip}")
    else:
        say(f"Resolved {args.host} to {server_ip} via DNS.")
    sock = connect_to_server(args.host, server_ip, args.port)
    say(f"Connected to {args.host} ({server_ip}) on TCP port {args.port}.",
        "Type 'help' at any time to see the commands.")
    return GameClient(sock, f"{server_ip}:{args.port}").run()


if __name__ == "__main__":
    exit_code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # The input thread may still be blocked in input().  os._exit() ends
    # the process without waiting for it; a normal exit could abort while
    # finalizing stdin ("could not acquire lock ... daemon threads").
    os._exit(exit_code)
