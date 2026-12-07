"""Message schemas: constants, builders, and validators.

Implements protocol blueprint sections 3-5 (sprint_1_protocol.md).

Serialization
    One build_*() function per message type.  Each returns a plain dict
    whose keys follow the blueprint schema order, so encode_frame()
    produces exactly the bytes shown in the blueprint wire examples.

Deserialization
    parse_frame() turns one framed line into a dict.  The server then calls
    validate_envelope() and validate_payload() (blueprint 5.2 steps 2-4
    and 6); the client calls validate_server_message().  Every problem is
    reported as a ProtocolError carrying a blueprint 5.1 error code.
"""
from __future__ import annotations

import json
import re
import time

# ---- Protocol constants (blueprint section 1.1) ----------------------------

DEFAULT_PORT = 5457           # port used in examples and the CML deployment
SERVER_ID = "SERVER"          # player_id of every server -> client message
TURN_TIMEOUT_S = 60           # seconds the active player has to move
NEXT_GAME_DELAY_S = 5         # pause between GAME_OVER and next GAME_START
RECONNECT_GRACE_S = 60        # how long a dropped player's seat is held
MAX_TEXT_LEN = 128            # longest allowed "message" / "reason" text
EMPTY = "-"                   # an empty board cell
ROLES = ("PLAYER_1", "PLAYER_2")
SYMBOLS = {"PLAYER_1": "X", "PLAYER_2": "O"}
CLIENT_MSG_TYPES = ("CONNECT", "MOVE", "DISCONNECT")
SERVER_MSG_TYPES = ("LOBBY_WAIT", "GAME_START", "STATE_UPDATE", "ERROR",
                    "GAME_OVER", "STATE_RESUME")
RESULTS = ("WIN", "DRAW", "FORFEIT")
FORFEIT_REASONS = ("DISCONNECT", "CONNECTION_LOST", "TIMEOUT")

# Error codes (blueprint section 5.1), each mapped to its "fatal" flag.
ERROR_CODES = {
    "NOT_YOUR_TURN": False,
    "OUT_OF_BOUNDS": False,
    "CELL_OCCUPIED": False,
    "MALFORMED_JSON": False,
    "INVALID_FIELD": False,
    "UNKNOWN_MSG_TYPE": False,
    "FRAME_TOO_LARGE": True,
    "PLAYER_ID_MISMATCH": False,
    "INVALID_NAME": False,
    "NAME_TAKEN": False,
    "ROOM_FULL": True,
    "UNEXPECTED_MESSAGE": False,
    "TURN_TIMEOUT": True,
    "SERVER_SHUTDOWN": True,
    "RECONNECT_DENIED": True,
}

# PLAYER_ID_PATTERN ^[A-Za-z0-9_-]{1,16}$, always used with fullmatch():
# re.match() with "$" would also accept a trailing newline ("Alice\n"),
# which blueprint section 2.5 forbids.
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-]{1,16}")
# SESSION_TOKEN_PATTERN ^[A-Za-z0-9_-]{16,64}$ (blueprint section 4.1).
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


def now() -> int:
    """Current Unix time in whole seconds (the envelope "timestamp")."""
    return int(time.time())


def is_valid_token(token: object) -> bool:
    """True if token is a well-formed session_token (blueprint 4.1)."""
    return isinstance(token, str) and _TOKEN_RE.fullmatch(token) is not None


def is_valid_alias(alias: object) -> bool:
    """True if alias is a legal player_id (blueprint section 3.2)."""
    return (isinstance(alias, str)
            and _ALIAS_RE.fullmatch(alias) is not None
            and alias.upper() != SERVER_ID)


# ---- Serialization: one builder per message type (blueprint section 4) ----

def make_envelope(msg_type: str, player_id: str, payload: dict | None,
                  *, ts: int | None = None) -> dict:
    """Common envelope; "payload" is left out when it is None (3.1)."""
    msg = {"msg_type": msg_type, "player_id": player_id}
    if payload is not None:
        msg["payload"] = payload
    msg["timestamp"] = now() if ts is None else ts
    return msg


def build_connect(player_id: str, session_token: str | None = None,
                  *, ts: int | None = None) -> dict:
    """CONNECT (4.1): the alias travels in the envelope.

    The optional payload carries the client's secret session_token.  The
    server binds it to the seat, and only a CONNECT presenting the same
    token can later take that seat back after a drop (section 7.7).
    """
    payload = ({"session_token": session_token}
               if session_token is not None else None)
    return make_envelope("CONNECT", player_id, payload, ts=ts)


def build_lobby_wait(message: str, *, ts: int | None = None) -> dict:
    """LOBBY_WAIT (4.2): registered and waiting for Player 2."""
    payload = {"players_connected": 1, "players_required": 2,
               "message": message}
    return make_envelope("LOBBY_WAIT", SERVER_ID, payload, ts=ts)


def build_game_start(game_number: int, your_role: str, player_1: str,
                     player_2: str, first_turn: str, turn_timeout_s: int,
                     *, ts: int | None = None) -> dict:
    """GAME_START (4.3): assigns roles; PLAYER_1 is X and PLAYER_2 is O."""
    payload = {
        "game_number": game_number,
        "your_role": your_role,
        "players": {
            "PLAYER_1": {"player_id": player_1, "symbol": "X"},
            "PLAYER_2": {"player_id": player_2, "symbol": "O"},
        },
        "first_turn": first_turn,
        "turn_timeout_s": turn_timeout_s,
    }
    return make_envelope("GAME_START", SERVER_ID, payload, ts=ts)


def build_move(player_id: str, row: int, col: int,
               *, ts: int | None = None) -> dict:
    """MOVE (4.4): the active player's chosen cell."""
    return make_envelope("MOVE", player_id, {"row": row, "col": col}, ts=ts)


def build_state_update(board: list, current_turn: str | None,
                       move_number: int, last_move: dict | None,
                       scores: dict, draws: int,
                       *, waiting_for: str | None = None,
                       reconnect_in_s: int | None = None,
                       message: str | None = None,
                       ts: int | None = None) -> dict:
    """STATE_UPDATE (4.5): full board, active turn, and scores.

    The board, last move, and scores are copied, so the message is a
    snapshot that later changes to the room cannot alter.  When the game
    is paused because a player dropped (4.5.1), the three optional fields
    waiting_for, reconnect_in_s, and message are added.
    """
    payload = {
        "board": [list(row) for row in board],
        "current_turn": current_turn,
        "move_number": move_number,
        "last_move": dict(last_move) if last_move is not None else None,
        "scores": dict(scores),
        "draws": draws,
    }
    if waiting_for is not None:
        payload["waiting_for"] = waiting_for
        payload["reconnect_in_s"] = reconnect_in_s
        payload["message"] = message
    return make_envelope("STATE_UPDATE", SERVER_ID, payload, ts=ts)


def build_state_resume(game_number: int, your_role: str, player_1: str,
                       player_2: str, board: list, current_turn: str | None,
                       move_number: int, last_move: dict | None,
                       scores: dict, draws: int, turn_timeout_s: int,
                       resumed_player: str,
                       *, ts: int | None = None) -> dict:
    """STATE_RESUME (4.9): a dropped player is back; the game continues.

    Sent to both players.  It carries everything GAME_START and
    STATE_UPDATE carry, so a client that lost all its state can redraw the
    game from this one message.
    """
    payload = {
        "game_number": game_number,
        "your_role": your_role,
        "players": {
            "PLAYER_1": {"player_id": player_1, "symbol": "X"},
            "PLAYER_2": {"player_id": player_2, "symbol": "O"},
        },
        "board": [list(row) for row in board],
        "current_turn": current_turn,
        "move_number": move_number,
        "last_move": dict(last_move) if last_move is not None else None,
        "scores": dict(scores),
        "draws": draws,
        "turn_timeout_s": turn_timeout_s,
        "resumed_player": resumed_player,
        "message": f"{resumed_player} reconnected. "
                   f"Game {game_number} resumes.",
    }
    return make_envelope("STATE_RESUME", SERVER_ID, payload, ts=ts)


def build_error(code: str, message: str, ref_msg_type: str | None,
                fatal: bool, *, ts: int | None = None) -> dict:
    """ERROR (4.6): sent only to the client whose message was rejected."""
    payload = {"code": code, "message": message,
               "ref_msg_type": ref_msg_type, "fatal": fatal}
    return make_envelope("ERROR", SERVER_ID, payload, ts=ts)


def build_disconnect(player_id: str, reason: str | None = None,
                     *, ts: int | None = None) -> dict:
    """DISCONNECT (4.7): graceful quit; payload only if there is a reason."""
    payload = {"reason": reason} if reason is not None else None
    return make_envelope("DISCONNECT", player_id, payload, ts=ts)


def build_game_over(result: str, winner: str | None,
                    winning_line: list | None, forfeit_reason: str | None,
                    scores: dict, draws: int, next_game_in_s: int | None,
                    *, ts: int | None = None) -> dict:
    """GAME_OVER (4.8): final outcome and final scores."""
    payload = {
        "result": result,
        "winner": winner,
        "winning_line": ([list(cell) for cell in winning_line]
                         if winning_line is not None else None),
        "forfeit_reason": forfeit_reason,
        "scores": dict(scores),
        "draws": draws,
        "next_game_in_s": next_game_in_s,
    }
    return make_envelope("GAME_OVER", SERVER_ID, payload, ts=ts)


# ---- Deserialization and validation (blueprint section 5) -----------------

class ProtocolError(Exception):
    """A rejected message, with the blueprint 5.1 error code to report."""

    def __init__(self, code: str, message: str,
                 ref_msg_type: str | None = None, fatal: bool = False):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.ref_msg_type = ref_msg_type
        self.fatal = fatal


def parse_frame(line: bytes) -> dict:
    """Decode one frame (without its delimiter) into a JSON object (5.2/1).

    RecursionError is caught too: a frame of deeply nested brackets
    exceeds Python's recursion limit inside json.loads().
    """
    try:
        msg = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        msg = None
    if not isinstance(msg, dict):
        raise ProtocolError("MALFORMED_JSON",
                            "Line is not a valid JSON object.")
    return msg


def _ref(msg: dict) -> str | None:
    """The msg_type to echo in ERROR.ref_msg_type, if it is usable."""
    msg_type = msg.get("msg_type")
    return msg_type if isinstance(msg_type, str) else None


def validate_envelope(msg: dict, registered_alias: str | None) -> str:
    """Server side, blueprint 5.2 steps 2-4.  Returns the msg_type.

    registered_alias is None until this socket has completed CONNECT; the
    identity check (step 4) is skipped until then.
    """
    msg_type, ref = msg.get("msg_type"), _ref(msg)
    if not isinstance(msg_type, str) or msg_type not in CLIENT_MSG_TYPES:
        shown = str(msg_type)[:40]
        raise ProtocolError("UNKNOWN_MSG_TYPE",
                            f"'{shown}' is not a client message type.", ref)
    player_id = msg.get("player_id")
    if type(player_id) is not str:
        raise ProtocolError("INVALID_FIELD",
                            "player_id must be a string.", ref)
    if type(msg.get("timestamp")) is not int:
        raise ProtocolError("INVALID_FIELD",
                            "timestamp must be an integer.", ref)
    if "payload" in msg and type(msg["payload"]) is not dict:
        raise ProtocolError("INVALID_FIELD",
                            "payload must be a JSON object.", ref)
    if msg_type == "CONNECT":
        if not is_valid_alias(player_id):
            raise ProtocolError(
                "INVALID_NAME",
                "Alias must be 1-16 letters, digits, _ or -.", ref)
    elif registered_alias is not None and player_id != registered_alias:
        raise ProtocolError(
            "PLAYER_ID_MISMATCH",
            f"This connection is registered as '{registered_alias}'.", ref)
    return msg_type


def validate_payload(msg: dict) -> dict:
    """Server side, blueprint 5.2 step 6.  Returns the payload ({} if none).

    Only types are checked here.  Range, turn, and cell checks need the
    game state, so the server's FSM does them (steps 7-9).
    """
    payload = msg.get("payload", {})
    ref = _ref(msg)
    if msg["msg_type"] == "CONNECT":
        token = payload.get("session_token")
        if token is not None and not is_valid_token(token):
            raise ProtocolError(
                "INVALID_FIELD",
                "payload.session_token must be 16-64 letters, digits, _ "
                "or -.", ref)
    elif msg["msg_type"] == "MOVE":
        for field in ("row", "col"):
            if type(payload.get(field)) is not int:   # bool is rejected
                raise ProtocolError(
                    "INVALID_FIELD", f"payload.{field} must be an integer.",
                    ref)
    elif msg["msg_type"] == "DISCONNECT":
        reason = payload.get("reason")
        if reason is not None and (type(reason) is not str
                                   or len(reason) > MAX_TEXT_LEN):
            raise ProtocolError(
                "INVALID_FIELD",
                f"payload.reason must be text of at most {MAX_TEXT_LEN} "
                "characters.", ref)
    return payload


# Field checks used by validate_server_message().  Integers are checked
# with type(...) is int because bool is a subclass of int (blueprint 3.2).

def _is_int(value: object) -> bool:
    return type(value) is int


def _is_str(value: object) -> bool:
    return type(value) is str


def _is_bool(value: object) -> bool:
    return type(value) is bool


def _optional(check):
    return lambda value: value is None or check(value)


def _one_of(choices: tuple):
    return lambda value: isinstance(value, str) and value in choices


def _is_index(value: object) -> bool:
    return _is_int(value) and 0 <= value <= 2


def _is_board(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(row, list) and len(row) == 3
                    and all(cell in ("X", "O", EMPTY) for cell in row)
                    for row in value))


def _is_scores(value: object) -> bool:
    return (isinstance(value, dict)
            and all(_is_str(k) and _is_int(v) for k, v in value.items()))


def _is_last_move(value: object) -> bool:
    return (isinstance(value, dict)
            and _is_str(value.get("player_id"))
            and value.get("symbol") in ("X", "O")
            and _is_index(value.get("row")) and _is_index(value.get("col")))


def _is_players(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(value.get(role), dict)
        and _is_str(value[role].get("player_id"))
        and value[role].get("symbol") == SYMBOLS[role]
        for role in ROLES)


def _is_winning_line(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(cell, list) and len(cell) == 2
                    and all(_is_index(i) for i in cell) for cell in value))


# Required payload fields of every server -> client message (schema card).
_SERVER_PAYLOAD_RULES = {
    "LOBBY_WAIT": (("players_connected", _is_int),
                   ("players_required", _is_int),
                   ("message", _is_str)),
    "GAME_START": (("game_number", _is_int),
                   ("your_role", _one_of(ROLES)),
                   ("players", _is_players),
                   ("first_turn", _is_str),
                   ("turn_timeout_s", _is_int)),
    "STATE_UPDATE": (("board", _is_board),
                     ("current_turn", _optional(_is_str)),
                     ("move_number", _is_int),
                     ("last_move", _optional(_is_last_move)),
                     ("scores", _is_scores),
                     ("draws", _is_int)),
    "ERROR": (("code", _is_str),
              ("message", _is_str),
              ("ref_msg_type", _optional(_is_str)),
              ("fatal", _is_bool)),
    "GAME_OVER": (("result", _one_of(RESULTS)),
                  ("winner", _optional(_is_str)),
                  ("winning_line", _optional(_is_winning_line)),
                  ("forfeit_reason", _optional(_one_of(FORFEIT_REASONS))),
                  ("scores", _is_scores),
                  ("draws", _is_int),
                  ("next_game_in_s", _optional(_is_int))),
    "STATE_RESUME": (("game_number", _is_int),
                     ("your_role", _one_of(ROLES)),
                     ("players", _is_players),
                     ("board", _is_board),
                     ("current_turn", _optional(_is_str)),
                     ("move_number", _is_int),
                     ("last_move", _optional(_is_last_move)),
                     ("scores", _is_scores),
                     ("draws", _is_int),
                     ("turn_timeout_s", _is_int),
                     ("resumed_player", _is_str),
                     ("message", _is_str)),
}

# Optional payload fields: checked only when present.
_SERVER_OPTIONAL_RULES = {
    "STATE_UPDATE": (("waiting_for", _is_str),
                     ("reconnect_in_s", _is_int),
                     ("message", _is_str)),
}


def validate_server_message(msg: dict) -> dict:
    """Client side: check a server message against the schema card.

    Returns the payload.  Unknown fields are ignored (blueprint 3.4).
    """
    msg_type, ref = msg.get("msg_type"), _ref(msg)
    if not isinstance(msg_type, str) or msg_type not in SERVER_MSG_TYPES:
        raise ProtocolError("UNKNOWN_MSG_TYPE",
                            "Not a server message type.", ref)
    if msg.get("player_id") != SERVER_ID or not _is_int(
            msg.get("timestamp")):
        raise ProtocolError("INVALID_FIELD",
                            "Bad envelope on a server message.", ref)
    payload = msg.get("payload")
    if type(payload) is not dict:
        raise ProtocolError("INVALID_FIELD", "payload must be an object.",
                            ref)
    for field, check in _SERVER_PAYLOAD_RULES[msg_type]:
        if field not in payload or not check(payload[field]):
            raise ProtocolError(
                "INVALID_FIELD",
                f"{msg_type} payload.{field} is missing or invalid.", ref)
    for field, check in _SERVER_OPTIONAL_RULES.get(msg_type, ()):
        if field in payload and not check(payload[field]):
            raise ProtocolError(
                "INVALID_FIELD", f"{msg_type} payload.{field} is invalid.",
                ref)
    return payload


def summarize(msg: dict) -> str:
    """One-line, human-readable description of a message (for logs)."""
    msg_type = msg.get("msg_type")
    p = msg.get("payload") or {}
    if msg_type == "CONNECT":              # never log the secret token
        has_token = ", session token" if p.get("session_token") else ""
        return f"CONNECT (player_id {msg.get('player_id')}{has_token})"
    if msg_type == "MOVE":
        return f"MOVE ({p.get('row')},{p.get('col')})"
    if msg_type == "DISCONNECT":
        return f"DISCONNECT ({p.get('reason') or 'no reason given'})"
    if msg_type == "LOBBY_WAIT":
        return f"LOBBY_WAIT ({p.get('message')})"
    if msg_type == "GAME_START":
        return (f"GAME_START (game {p.get('game_number')}, "
                f"{p.get('your_role')}, first turn {p.get('first_turn')})")
    if msg_type == "STATE_UPDATE" and p.get("waiting_for") is not None:
        return (f"STATE_UPDATE (PAUSED: {p.get('message')} | "
                f"move {p.get('move_number')}, turn {p.get('current_turn')}, "
                f"scores {p.get('scores')}, draws {p.get('draws')})")
    if msg_type == "STATE_UPDATE":
        return (f"STATE_UPDATE (move {p.get('move_number')}, "
                f"turn {p.get('current_turn')}, scores {p.get('scores')}, "
                f"draws {p.get('draws')})")
    if msg_type == "STATE_RESUME":
        return (f"STATE_RESUME (game {p.get('game_number')}, "
                f"{p.get('your_role')}, {p.get('resumed_player')} is back, "
                f"move {p.get('move_number')}, "
                f"turn {p.get('current_turn')}, scores {p.get('scores')}, "
                f"draws {p.get('draws')})")
    if msg_type == "ERROR":
        fatal = ", fatal" if p.get("fatal") else ""
        return f"ERROR ({p.get('code')}{fatal}: {p.get('message')})"
    if msg_type == "GAME_OVER":
        return (f"GAME_OVER ({p.get('result')}, winner {p.get('winner')}, "
                f"scores {p.get('scores')}, draws {p.get('draws')})")
    return str(msg_type)
