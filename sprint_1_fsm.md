# Tic-Tac-Toe Game State Machine (FSM) Specification

| | |
|---|---|
| **Project** | CS 457 Networked Tic-Tac-Toe |
| **Author** | Evan Lira |
| **Spec version** | 1.2 (implements protocol version 1.3) |
| **Last updated** | 2026-12-06 (Sprint 5) |
| **File** | `sprint_1_fsm.md` (renamed from `docs/fsm_specification.md` for the final documentation package) |
| **Companion documents** | [`sprint_1_protocol.md`](sprint_1_protocol.md) (messages, framing, error codes) · [`sprint_2_concurrency.md`](sprint_2_concurrency.md) (threads and locking) · [`docs/ai_prompts.md`](docs/ai_prompts.md) (AI constraint strategy) |

This document specifies the **server-side game engine**: every state, every transition, how player moves (valid and invalid) are handled, and how the engine reacts when a connection ends gracefully or abruptly. Message formats are defined in the protocol blueprint. Section references written as **B§n** point to [`sprint_1_protocol.md`](sprint_1_protocol.md).

**Sprint 5 addition:** stateful reconnection. If a player's connection drops in the middle of a game, the engine no longer ends the game. It holds the game in a new waiting state, `WAITING_FOR_RECONNECT`, for `RECONNECT_GRACE_S` (60 s). If the same player connects again within that time, the game resumes exactly where it stopped (transitions T22–T25).

---

## Contents

1. [Engine Model](#1-engine-model)
2. [Game Engine State Diagram](#2-game-engine-state-diagram)
3. [State Handling Logic](#3-state-handling-logic)
4. [Handling Player Moves](#4-handling-player-moves)
5. [Connection Termination & Socket Lifecycle](#5-connection-termination--socket-lifecycle)
6. [Run-to-Completion Rules & Race Conditions](#6-run-to-completion-rules--race-conditions)
7. [Revision History](#7-revision-history)

### Sprint 1 Requirements Traceability

| Requirement | Where it is met |
|---|---|
| **2.3** Server-side state engine with explicit state transitions | [§2](#2-game-engine-state-diagram) (diagram), [§2.2](#22-state-transition-table) (transition table), [§3](#3-state-handling-logic) (per-state logic) |
| **2.3** Diagrams in Mermaid `stateDiagram-v2`, embedded in Markdown | [§2.1](#21-diagram), [§4.1](#41-move-evaluation-diagram), [§5.4](#54-socket-lifecycle-diagram) |
| Valid moves | [§4.2](#42-valid-moves) |
| Invalid moves | [§4.3](#43-invalid-moves) |
| Unexpected client disconnections (abrupt and orderly) | [§5](#5-connection-termination--socket-lifecycle) |
| **2.4.1** Application `DISCONNECT` vs. TCP FIN vs. TCP RST / hard drops | [§5.1](#51-how-a-connection-can-end) |
| **2.4.2** TCP EOF (0-byte) rule | [§5.2](#52-the-tcp-eof-0-byte-rule) |
| **2.4.3** Socket exceptions during network drops | [§5.3](#53-socket-exceptions) |
| Socket lifecycle management | [§5.4](#54-socket-lifecycle-diagram), [§5.5](#55-reference-session-loop-python) |
| **Sprint 5** Stateful disconnect & reconnect: game state kept during a grace period, returning player re-attached, `STATE_RESUME` | [§2.2](#22-state-transition-table) (T22–T25), [§3.9](#39-waiting_for_reconnect-sprint-5), [§5.1](#51-how-a-connection-can-end), [§5.6](#56-disconnect-outcomes-by-state), [§6](#6-run-to-completion-rules--race-conditions) |

---

## 1. Engine Model

The server runs **one game room** with two player slots. The room is a single finite state machine (the *game engine*). Each client connection also has a small *socket lifecycle* (§5.4) that turns network activity into engine events.

### 1.1 States

| State | Kind | Meaning |
|---|---|---|
| `INIT` | Transient | Server process starting: bind and listen |
| `WAITING_FOR_PLAYERS` | **Waiting** | 0 or 1 registered players; waiting for the room to fill |
| `GAME_START` | Transient | Initialize the board, assign roles and first turn, announce the game |
| `PLAYER_TURN` | **Waiting** | A game is running; waiting for the active player's `MOVE` |
| `EVALUATE_MOVE` | Transient | Validate a received `MOVE` |
| `CHECK_WIN_DRAW` | Transient | Apply rules after an accepted move: win, draw, or next turn |
| `WAITING_FOR_RECONNECT` | **Waiting** | *Sprint 5.* A player's connection dropped mid-game. The game is paused and held in memory for up to `RECONNECT_GRACE_S` (60 s) while that player is `TEMPORARILY_DISCONNECTED`. |
| `GAME_OVER` | **Waiting** | Game finished; final results broadcast; waiting out the next-game delay |
| `CLEANUP` | Transient | A player left: reset the match and return any remaining player to the lobby |

The engine only waits in the four **waiting** states, so events can only arrive there. Transient states finish their actions and move on immediately, inside the same event (§6).

### 1.2 Events

| Event | Source |
|---|---|
| `CONNECT(P)` | A valid frame with `msg_type` `CONNECT` from socket P. In `WAITING_FOR_RECONNECT`, a `CONNECT` whose `player_id` is the dropped player's alias **and whose `session_token` matches the token that player registered with** is a **reconnection** (T23). The same alias with a missing or wrong token is rejected with fatal `RECONNECT_DENIED`. |
| `MOVE(P, row, col)` | A frame with `msg_type` `MOVE` from registered player P |
| `CLIENT_DISCONNECTED(P, reason)` | P's socket lifecycle (§5): a `DISCONNECT` message, EOF, a socket exception, a failed send, or a fatal protocol error. `reason` is `DISCONNECT`, `CONNECTION_LOST`, or `TIMEOUT`. A fatal protocol error is flagged *no grace*: it never pauses the game. |
| `TURN_TIMEOUT` | The turn timer (`TURN_TIMEOUT_S`, B§7.4) |
| `NEXT_GAME_TIMER` | The next-game timer (`NEXT_GAME_DELAY_S`, B§7.4) |
| `RECONNECT_TIMEOUT` | *Sprint 5.* The reconnect timer (`RECONNECT_GRACE_S` = 60 s), started on entry to `WAITING_FOR_RECONNECT` (T22) |
| `SHUTDOWN` | Server operator (Ctrl-C / SIGTERM) |

### 1.3 Room Data

The extended state that transitions read and write:

| Variable | Type | Initial value |
|---|---|---|
| `players` | `{"PLAYER_1": Player or None, "PLAYER_2": Player or None}`, where a Player is `{player_id, symbol, sock, status}`. `status` is `CONNECTED`, or `TEMPORARILY_DISCONNECTED` while the player's seat is held for a reconnect; then `sock` is `None`. | both `None` |
| `board` | 3×3 of `"X"`, `"O"`, `"-"` | all `"-"` |
| `current_turn` | `PlayerId` or `None` | `None` |
| `first_turn` | `PlayerId` or `None` | `None` |
| `move_number` | `int` 0–9 | `0` |
| `game_number` | `int` | `0` (no game played yet in this match) |
| `scores` | `{PlayerId: int}` | `{}` |
| `draws` | `int` | `0` |
| `last_result` | `"WIN"`, `"DRAW"`, `"FORFEIT"`, or `None` | `None` |
| `turn_timer`, `next_game_timer`, `reconnect_timer` | timer handle or `None`. At most one runs at a time. | `None` |

In the tables below, **P** is the player who caused the event and **Q** is the opponent.

---

## 2. Game Engine State Diagram

### 2.1 Diagram

The layout follows the course's example FSM. It adds `CHECK_WIN_DRAW` (from the SOW), automatic next games, forfeits, and disconnect handling. Sprint 5 adds `WAITING_FOR_RECONNECT` and the four transitions around it.

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> WAITING_FOR_PLAYERS : Server started & listening
    WAITING_FOR_PLAYERS --> WAITING_FOR_PLAYERS : 1st CONNECT / assign Player 1 (X), LOBBY_WAIT
    WAITING_FOR_PLAYERS --> GAME_START : 2nd CONNECT / assign Player 2 (O), 2 clients connected
    GAME_START --> PLAYER_TURN : Initialize board, send roles / GAME_START + STATE_UPDATE
    PLAYER_TURN --> EVALUATE_MOVE : MOVE
    EVALUATE_MOVE --> PLAYER_TURN : Invalid or out-of-turn / ERROR, keep running
    EVALUATE_MOVE --> CHECK_WIN_DRAW : Valid move / place symbol
    CHECK_WIN_DRAW --> PLAYER_TURN : No result / next player's turn + STATE_UPDATE
    CHECK_WIN_DRAW --> GAME_OVER : Victory or draw detected
    PLAYER_TURN --> GAME_OVER : Player quits (DISCONNECT) or turn timeout / opponent wins by forfeit
    PLAYER_TURN --> WAITING_FOR_RECONNECT : Connection drops (FIN, RST, failed send) / keep game in memory, paused STATE_UPDATE to opponent
    WAITING_FOR_RECONNECT --> PLAYER_TURN : CONNECT with the dropped alias / STATE_RESUME to both
    WAITING_FOR_RECONNECT --> GAME_OVER : 60 s grace period expires / opponent wins by forfeit
    WAITING_FOR_RECONNECT --> CLEANUP : Remaining player leaves too / match abandoned
    GAME_OVER --> GAME_START : Next-game delay elapsed / reset board, alternate first turn
    GAME_OVER --> CLEANUP : Forfeit, or a player leaves between games
    CLEANUP --> WAITING_FOR_PLAYERS : Reset state / remaining player becomes Player 1, LOBBY_WAIT
```

**Reading the diagram:**
- Labels use the form *event / action*.
- In `GAME_OVER` the server broadcasts the final results (B§4.8). After a win or draw, it waits `NEXT_GAME_DELAY_S` (5 s) and starts the next game with the first turn alternated. After a forfeit, it goes straight to `CLEANUP`.
- **Disconnects can happen in every waiting state.** In `WAITING_FOR_PLAYERS` the slot is simply freed (T4). In `PLAYER_TURN` a deliberate quit (`DISCONNECT`) or a turn timeout is a forfeit (T12, T13), while a **dropped connection pauses the game** (T22). In `WAITING_FOR_RECONNECT` the dropped player can come back (T23); otherwise the grace timer ends the game (T24), or the match is abandoned if the other player leaves too (T25). In `GAME_OVER` the next game is canceled (T16). §5 explains how each kind of disconnect is detected.
- Server shutdown can happen in any waiting state (T21). It is left out of the diagram to keep it readable.

### 2.2 State Transition Table

This is the normative definition. The server implements exactly these transitions and no others.

| # | From | Event | Guard | Actions | To |
|---|---|---|---|---|---|
| T1 | `INIT` | Server started | Listening socket bound on `DEFAULT_PORT` | Reset room data (§1.3) | `WAITING_FOR_PLAYERS` |
| T2 | `WAITING_FOR_PLAYERS` | `CONNECT(P)` | Room empty; alias valid | Register P as `PLAYER_1` (`X`). `LOBBY_WAIT` → P. | `WAITING_FOR_PLAYERS` |
| T3 | `WAITING_FOR_PLAYERS` | `CONNECT(P)` | One player waiting; alias valid and not taken | Register P as `PLAYER_2` (`O`). | `GAME_START` |
| T4 | `WAITING_FOR_PLAYERS` | `CLIENT_DISCONNECTED(P)` | P is the waiting player | Free P's slot and alias. | `WAITING_FOR_PLAYERS` |
| T5 | `GAME_START` | *(entry)* | — | See §3.3: set `game_number`, `first_turn`, `board`, `current_turn`. `GAME_START` → each player, then `STATE_UPDATE` → both. Start `turn_timer`. | `PLAYER_TURN` |
| T6 | `PLAYER_TURN` | `MOVE(P)` | — | Hand the move to validation (§4). | `EVALUATE_MOVE` |
| T7 | `EVALUATE_MOVE` | *(entry)* | Any check in B§5.2 fails | `ERROR` (non-fatal) → P. Board, turn, and `turn_timer` unchanged. | `PLAYER_TURN` |
| T8 | `EVALUATE_MOVE` | *(entry)* | All checks pass | `board[row][col]` = P's symbol. `move_number` += 1. | `CHECK_WIN_DRAW` |
| T9 | `CHECK_WIN_DRAW` | *(entry)* | No three-in-a-row; `move_number` < 9 | `current_turn` = Q. Restart `turn_timer`. `STATE_UPDATE` → both. | `PLAYER_TURN` |
| T10 | `CHECK_WIN_DRAW` | *(entry)* | P has three in a row | `scores[P]` += 1. `last_result` = `WIN`. | `GAME_OVER` |
| T11 | `CHECK_WIN_DRAW` | *(entry)* | No three-in-a-row; `move_number` = 9 | `draws` += 1. `last_result` = `DRAW`. | `GAME_OVER` |
| T12 | `PLAYER_TURN` | `CLIENT_DISCONNECTED(P, reason)` | Either player's turn. `reason` is `DISCONNECT` (the player typed `quit`), or the departure is a fatal protocol error (*no grace*). A dropped connection is T22 instead. | Free P's slot. `scores[Q]` += 1. `last_result` = `FORFEIT`, with `forfeit_reason` = `reason`. | `GAME_OVER` |
| T13 | `PLAYER_TURN` | `TURN_TIMEOUT` | — | `ERROR TURN_TIMEOUT` (fatal) → active player P, then tear down P's socket (§5.4). Free P's slot. `scores[Q]` += 1. `last_result` = `FORFEIT`, with `forfeit_reason` = `TIMEOUT`. | `GAME_OVER` |
| T14 | `GAME_OVER` | *(entry)* | `last_result` is `FORFEIT` | Stop `turn_timer`. `GAME_OVER` (`FORFEIT`, `next_game_in_s: null`) → Q. | `CLEANUP` |
| T15 | `GAME_OVER` | *(entry)* | `last_result` is `WIN` or `DRAW` | Stop `turn_timer`. `current_turn` = `None`. `STATE_UPDATE` → both, then `GAME_OVER` (`next_game_in_s` = 5) → both. Start `next_game_timer`. | `GAME_OVER` (waits) |
| T16 | `GAME_OVER` | `CLIENT_DISCONNECTED(P)` | Waiting for next game | Cancel `next_game_timer`. Free P's slot. Not a forfeit; scores unchanged. | `CLEANUP` |
| T17 | `GAME_OVER` | `NEXT_GAME_TIMER` | Both players still registered | — | `GAME_START` |
| T18 | `CLEANUP` | *(entry)* | Q still registered | Reset match: `scores` = `{Q: 0}`, `draws` = 0, `game_number` = 0. Q becomes `PLAYER_1` (`X`). `LOBBY_WAIT` → Q. | `WAITING_FOR_PLAYERS` |
| T19 | `CLEANUP` | *(entry)* | No players left | Reset room data. | `WAITING_FOR_PLAYERS` |
| T20 | any waiting state | `CONNECT` from a new socket | Alias invalid or taken, room full, or (in `WAITING_FOR_RECONNECT`) any alias other than the dropped player's | `ERROR INVALID_NAME` / `NAME_TAKEN` (non-fatal), or `ROOM_FULL` (fatal, then close that socket). Room state is unchanged. | *(unchanged)* |
| T21 | any waiting state | `SHUTDOWN` | — | Cancel timers. `ERROR SERVER_SHUTDOWN` (fatal) → every registered player. Tear down all sockets and the listening socket. | *(terminated)* |
| T22 | `PLAYER_TURN` | `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` | P's connection dropped without `DISCONNECT`: EOF, RST (`ConnectionResetError`), another socket error, or a failed send. Not a fatal protocol error. | P becomes `TEMPORARILY_DISCONNECTED`: forget P's socket, keep P's seat, alias, and role. Stop `turn_timer`. `board`, `move_number`, `current_turn`, `scores`, `draws`, and `game_number` stay exactly as they are (logged as "Game state kept in memory"). `STATE_UPDATE` with `waiting_for` = P, `reconnect_in_s` = 60, and `message` = "P disconnected. Waiting for reconnect..." → Q. Start `reconnect_timer`. | `WAITING_FOR_RECONNECT` |
| T23 | `WAITING_FOR_RECONNECT` | `CONNECT` from a new socket | `player_id` is P's alias **and** `session_token` equals P's registered token (constant-time compare), within the grace period | Attach the new socket to P's held seat; P is `CONNECTED` again. Cancel `reconnect_timer`. `STATE_RESUME` (full game snapshot, `resumed_player` = P) → P, then → Q, each with its own `your_role`. Start a fresh `turn_timer` for `current_turn`. | `PLAYER_TURN` |
| T24 | `WAITING_FOR_RECONNECT` | `RECONNECT_TIMEOUT` | Timer still current (R5) | Free P's seat. `scores[Q]` += 1. `last_result` = `FORFEIT`, with `forfeit_reason` = `CONNECTION_LOST`. | `GAME_OVER` (then T14 → `CLEANUP` → T18) |
| T25 | `WAITING_FOR_RECONNECT` | `CLIENT_DISCONNECTED(Q, reason)` | The remaining player quits or drops too | Cancel `reconnect_timer`. Free both seats. No `GAME_OVER` is sent (nobody is left to receive it). | `CLEANUP` (then T19) |

**Stale connection (T22 and T23 in one event).** In `PLAYER_TURN`, a `CONNECT` from a new socket whose alias belongs to a player who still *looks* connected, and which carries that player's **session token**, means the old connection died without the server noticing (for example, the client's TCP reset was lost on the impaired link and no keepalive probe had gone out yet). The engine shuts the old socket down and runs T22 immediately followed by T23, so the game resumes on the new socket. The same alias **without** the token gets `ROOM_FULL` (T20), so a live player cannot be kicked out.

**Hijack protection.** A held seat (or a live one) is only ever re-attached for the client that presents the seat's `session_token`. A `CONNECT` for a held seat with a missing or wrong token gets fatal `RECONNECT_DENIED` and changes nothing: the state stays `WAITING_FOR_RECONNECT` and the grace timer keeps running.

Messages that are valid but not allowed in the current state (e.g. `MOVE` while in `WAITING_FOR_PLAYERS`) get `ERROR UNEXPECTED_MESSAGE` and cause no transition (B§6.2). In `WAITING_FOR_RECONNECT`, a `MOVE` from the remaining player gets `UNEXPECTED_MESSAGE` with the text "Game paused: waiting for P to reconnect."

---

## 3. State Handling Logic

### 3.1 `INIT`

- **Entry:** create a TCP socket, set `SO_REUSEADDR` (so a restarted server can rebind right away), `bind(("0.0.0.0", DEFAULT_PORT))`, `listen()`, and reset room data.
- **Exit:** T1 → `WAITING_FOR_PLAYERS`. If `bind()` fails (e.g. the port is in use), log the error and exit the process. No client exists yet, so no protocol messages are involved.

### 3.2 `WAITING_FOR_PLAYERS`

- **Holds:** 0 or 1 registered players.
- **Handles:** `CONNECT` (T2, T3, T20), `CLIENT_DISCONNECTED` of the waiting player (T4), `SHUTDOWN` (T21).
- **Rejects:** `MOVE` → `ERROR UNEXPECTED_MESSAGE`.
- **Known limit:** if the waiting player's host vanishes without FIN or RST, the server cannot tell yet. It is detected once the game starts, by the turn timer or a failed send (§5.1).

### 3.3 `GAME_START` (transient)

Entry actions, in order:
1. If `game_number` is 0 (new match): `game_number` = 1, `first_turn` = random choice of the two aliases, `scores` = `{P1: 0, P2: 0}`.
   Otherwise: `game_number` += 1 and `first_turn` = the player who did **not** move first last game.
2. `board` = all `"-"`, `move_number` = 0, `current_turn` = `first_turn`, `last_result` = `None`.
3. Send `GAME_START` to each player with its own `your_role`, then send `STATE_UPDATE` to both (B§6.3 rule 1).
4. Start `turn_timer`.

Exit: T5 → `PLAYER_TURN`.

### 3.4 `PLAYER_TURN`

- **Holds:** a running game. `current_turn` names the active player, and `turn_timer` is running.
- **Handles:** `MOVE` from **either** player (T6; an out-of-turn move is rejected in `EVALUATE_MOVE`), `CLIENT_DISCONNECTED` from either player (T12 for a `DISCONNECT` or a fatal protocol error, T22 for a dropped connection), `TURN_TIMEOUT` (T13), `SHUTDOWN` (T21).
- **Rejects:** `CONNECT` from a registered socket → `UNEXPECTED_MESSAGE`. `CONNECT` from a new socket → `ROOM_FULL` (T20), except the stale-connection case in §2.2 (same alias and session token: T22 + T23).

### 3.5 `EVALUATE_MOVE` (transient)

Runs the validation pipeline (§4.1, B§5.2). Exit: T7 (invalid) → `PLAYER_TURN`, or T8 (valid) → `CHECK_WIN_DRAW`.

### 3.6 `CHECK_WIN_DRAW` (transient)

Checks the eight lines in a fixed order: rows 0→2, columns 0→2, main diagonal, anti-diagonal. The first complete line of P's symbol is the `winning_line`. Exit: T9 (no result), T10 (win), or T11 (draw). A win is checked **before** a draw, so a ninth move that completes a line is a win.

### 3.7 `GAME_OVER`

- **Entry:** T14 (forfeit: notify Q, then go straight on to `CLEANUP`) or T15 (win or draw: broadcast the final `STATE_UPDATE` and `GAME_OVER`, start `next_game_timer`, and wait).
- **Handles while waiting:** `NEXT_GAME_TIMER` (T17), `CLIENT_DISCONNECTED` (T16), `SHUTDOWN` (T21).
- **Rejects:** `MOVE` → `UNEXPECTED_MESSAGE`. The board is final.

### 3.8 `CLEANUP` (transient)

Resets the match, keeps any remaining player as the new `PLAYER_1`, and sends that player `LOBBY_WAIT` (T18 or T19). Sockets of departed players are already closed by their lifecycle (§5.4). `CLEANUP` only resets room data.

### 3.9 `WAITING_FOR_RECONNECT` (Sprint 5)

- **Entry (T22):** P's socket is forgotten and P is marked `TEMPORARILY_DISCONNECTED`. P keeps the seat, alias, and role. `turn_timer` is stopped, because a player who is not connected cannot be timed out; a fresh turn timer starts on resume. The game data (`board`, `move_number`, `current_turn`, `scores`, `draws`, `game_number`, `last_move`) is not touched, and the server logs it, e.g. `Game state kept in memory: game 2, board X--/-O-/--O, move 3, turn Alice, scores {'Alice': 1, 'Bob': 0}, draws 0`. Q gets a `STATE_UPDATE` with the unchanged board plus `waiting_for`, `reconnect_in_s`, and `message`, and `reconnect_timer` starts.
- **Holds:** a paused game with one `CONNECTED` player (Q) and one `TEMPORARILY_DISCONNECTED` player (P, `sock` = `None`). Only `reconnect_timer` is running.
- **Handles:** `CONNECT` with P's alias and P's session token from a new socket (T23), `RECONNECT_TIMEOUT` (T24), `CLIENT_DISCONNECTED` of Q (T25), `SHUTDOWN` (T21).
- **Rejects:** `MOVE` from Q → `UNEXPECTED_MESSAGE` ("Game paused: waiting for P to reconnect."), and nothing changes. `CONNECT` with any other alias from a new socket → fatal `ROOM_FULL` (T20). `CONNECT` with P's alias but a missing or wrong session token → fatal `RECONNECT_DENIED`, and the seat stays held (hijack protection). `CONNECT` from Q's own registered socket → `UNEXPECTED_MESSAGE`.
- **Exit:**
  - T23 restores play. The server logs `Session token verified. Re-attached P to the new connection from ip:port after n s away` and `Restored game n: ...`, then sends `STATE_RESUME`, first to P and then to Q.
  - T24 ends the game as a forfeit with `forfeit_reason` `CONNECTION_LOST`.
  - T25 abandons the match.
- **Scope:** only a drop in `PLAYER_TURN` gets a grace period.
  - In the lobby there is no game to keep (T4).
  - Between games the result is already final, so a drop there ends the match as before (T16).
  - A graceful `DISCONNECT` is a deliberate exit and is still a forfeit (T12).
- **Client side:** the client's `quit` command sends `DISCONNECT` (forfeit). Ctrl-C closes the socket with `SO_LINGER` 0, which sends a TCP RST. The server then sees `ConnectionResetError` and takes T22. Running the client again with the same name sends the same session token (read from the client's local session file) and triggers T23. A client without that token gets `RECONNECT_DENIED`.

---

## 4. Handling Player Moves

### 4.1 Move Evaluation Diagram

Expands `EVALUATE_MOVE` and `CHECK_WIN_DRAW` from §2.1. Each diamond is one check from B§5.2, in order.

```mermaid
stateDiagram-v2
    state well_formed <<choice>>
    state senders_turn <<choice>>
    state in_bounds <<choice>>
    state cell_empty <<choice>>
    state outcome <<choice>>

    PLAYER_TURN --> well_formed : MOVE frame received
    well_formed --> PLAYER_TURN : malformed / ERROR MALFORMED_JSON, INVALID_FIELD or PLAYER_ID_MISMATCH
    well_formed --> senders_turn : well-formed
    senders_turn --> PLAYER_TURN : not sender's turn / ERROR NOT_YOUR_TURN
    senders_turn --> in_bounds : sender is current_turn
    in_bounds --> PLAYER_TURN : row or col outside 0-2 / ERROR OUT_OF_BOUNDS
    in_bounds --> cell_empty : row and col in 0-2
    cell_empty --> PLAYER_TURN : cell taken / ERROR CELL_OCCUPIED
    cell_empty --> CHECK_WIN_DRAW : cell is "-" / place symbol, move_number + 1
    CHECK_WIN_DRAW --> outcome
    outcome --> GAME_OVER : three in a row / WIN
    outcome --> GAME_OVER : board full / DRAW
    outcome --> PLAYER_TURN : otherwise / switch turn, STATE_UPDATE
```

### 4.2 Valid Moves

A move is valid when it passes every check: it is well formed, comes from `current_turn`, has `row` and `col` in 0–2, and targets a `"-"` cell. The engine then does the following, all within one event:

1. Places the sender's symbol and increments `move_number` (T8).
2. Checks for a win, then for a draw (T10, T11).
3. If the game continues: switches `current_turn` to the opponent, **restarts** the turn timer, and broadcasts `STATE_UPDATE` (T9).
4. If the game ended: broadcasts the final `STATE_UPDATE` (`current_turn: null`) followed by `GAME_OVER` (T15).

Example on the wire: the full game in B§8.5.

### 4.3 Invalid Moves

An invalid move **never** changes the room state and **never ends the session loop or crashes the server**. The sender gets one non-fatal `ERROR`, the loop goes on reading frames, and the sender stays the active player (if they were). The turn timer is **not** reset, so a client cannot stall the game by sending bad moves.

| Invalid move | Detected at | `ERROR` code | Effect |
|---|---|---|---|
| Not valid JSON / truncated line | Parse | `MALFORMED_JSON` | Frame ignored; stream stays in sync (B§2.4) |
| `row`/`col` missing or not an integer (e.g. `"1"`, `true`) | Schema check | `INVALID_FIELD` | Ignored |
| `player_id` is not the sender's registered alias | Identity check | `PLAYER_ID_MISMATCH` | Ignored. Prevents moving for the opponent. |
| `MOVE` while no game is running (`WAITING_FOR_PLAYERS`, `GAME_OVER`) | State check | `UNEXPECTED_MESSAGE` | Ignored |
| `MOVE` while the game is paused (`WAITING_FOR_RECONNECT`) | State check | `UNEXPECTED_MESSAGE` | Ignored; the board stays as it was when the opponent dropped |
| From the player who is not `current_turn` | Turn check | `NOT_YOUR_TURN` | Ignored |
| `row` or `col` outside 0–2 | Bounds check | `OUT_OF_BOUNDS` | Ignored; still the sender's turn |
| Target cell is `"X"` or `"O"` | Occupancy check | `CELL_OCCUPIED` | Ignored; still the sender's turn |

Examples of each on the wire: B§8.6.

---

## 5. Connection Termination & Socket Lifecycle

### 5.1 How a Connection Can End

| How it ends | What happens on the wire | How the server detects it | Engine event |
|---|---|---|---|
| **Application-layer disconnect**: player types `quit` | Client sends `DISCONNECT`, then `close()` (FIN) | A complete `DISCONNECT` frame is dispatched | `CLIENT_DISCONNECTED(P, DISCONNECT)` → forfeit (T12) |
| **Transport-layer teardown**: client process exits or calls `close()` without sending `DISCONNECT` | TCP FIN (4-way close) | `recv()` returns `b""` (EOF, §5.2) | `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` → pause (T22) |
| **Abrupt termination**: player presses Ctrl-C (the client closes with `SO_LINGER` 0), or the client is killed (`kill -9`) or crashes with unread data | Ctrl-C sends RST. A killed process's kernel still closes the socket: FIN, or RST if unread data was queued. | `recv()` raises `ConnectionResetError` (§5.3), or returns `b""` | `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` → pause (T22) |
| **Hard drop**: CML node powered off, router link cut, cable pulled | **Nothing is sent.** No FIN and no RST reach the server. | The turn timer (`TURN_TIMEOUT_S`). A send to the dead client may fail once TCP retransmissions give up, or the client's host answers later segments with RST. Since Sprint 5 the server's TCP keepalive (probes after 5 s idle, B§7.1) notices it within about 21 s. A reconnect with the player's session token is also recognized (stale connection, §2.2). | `TURN_TIMEOUT` → T13, or `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` → T22 |
| **Server-initiated**: fatal protocol error, turn timeout, shutdown | Server sends a fatal `ERROR`, then `shutdown(SHUT_RDWR)` (FIN) | The server decides it | T13, T21, or `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` with no grace (T12) |

A killed process (`kill -9`) and a hard drop behave differently. When a process is killed, the client's operating system is still running and closes the socket for it, so the server sees FIN or RST right away. When a host loses power or its link is cut, nothing at all reaches the server. A blocked `recv()` would wait forever, which is why the engine has an application-level turn timer (B§7.4) and, since Sprint 5, TCP keepalive on every client socket (B§7.1).

**Sprint 5: pause instead of forfeit.** In `PLAYER_TURN`, every `CONNECTION_LOST` departure except a fatal protocol error pauses the game (T22) and holds it for `RECONNECT_GRACE_S`. Only a `DISCONNECT` message (the player typed `quit`), a fatal protocol error, and a turn timeout still end the game immediately. In the lobby and between games, departures are handled as before (T4, T16).

### 5.2 The TCP EOF (0-Byte) Rule

When the peer closes its side cleanly, `recv()` does **not** raise an exception. It returns `b""` (EOF), the POSIX signal that the peer will send nothing more. Every receive loop in this project follows these rules:

1. **Check for EOF on every `recv()`:** `if not data: break`. A loop that skips this check spins forever at 100% CPU, because every later `recv()` returns `b""` immediately.
2. **Discard any partial frame** still in the `FrameReader` buffer. Bytes without a terminating `\n` are never processed (B§2.4 rule 7).
3. **Raise exactly one `CLIENT_DISCONNECTED` event**, then `close()` the socket (the `finally:` block in §5.5).

The client applies the same rule to the server's socket: on EOF it prints "Connection to server lost" and exits (B§7.6).

### 5.3 Socket Exceptions

Network failures appear as exceptions from `recv()`, `send()`, or `sendall()`. Every dispatch loop catches them so the server never crashes and the engine is always told:

| Exception | Cause | Handling |
|---|---|---|
| `ConnectionResetError` | Peer sent TCP RST (crashed, closed with unread data, or the player pressed Ctrl-C) | `CLIENT_DISCONNECTED(P, CONNECTION_LOST)`, which pauses a running game (T22) |
| `BrokenPipeError` | Writing to a socket whose peer already closed (EPIPE) | Same. Python ignores `SIGPIPE`, so this arrives as an exception instead of killing the process. |
| `ConnectionAbortedError` | Connection aborted by the local stack | Same |
| `TimeoutError` | A configured socket timeout expired, or TCP retransmissions gave up (`ETIMEDOUT`) | Same. No timeout is set on the blocking `recv()`, because a player legitimately stays silent while the opponent thinks. Silent peers are handled by the turn timer instead. |
| Other `OSError` (e.g. `EHOSTUNREACH`) | Any other socket-level failure | Same |
| `FrameTooLarge` | 4096 bytes received without a `\n` (B§2.4 rule 6) | Fatal `ERROR FRAME_TOO_LARGE` → P, then `CLIENT_DISCONNECTED(P, CONNECTION_LOST)` with **no grace period**: a protocol violation is not a network drop, so a running game ends as a forfeit (T12) |

**Failures while sending.** A broadcast can fail on Q's socket in the middle of a transition (e.g. Q vanished). The send helper catches the exception, marks Q as dead, and the engine processes `CLIENT_DISCONNECTED(Q, CONNECTION_LOST)` **after** the current transition finishes (§6). In `PLAYER_TURN` that pauses the game (T22). A failed send never interrupts a transition halfway.

### 5.4 Socket Lifecycle Diagram

Each accepted connection follows this lifecycle. It is the bridge between raw socket activity and engine events. The four middle states correspond to the four ways a registered player's connection can end (§5.1).

```mermaid
stateDiagram-v2
    state "Graceful quit (DISCONNECT message)" as APP_QUIT
    state "Orderly close (TCP FIN)" as TCP_FIN
    state "Abrupt drop (TCP RST or socket error)" as TCP_RST
    state "Server-initiated close" as SERVER_CLOSE

    [*] --> AWAITING_CONNECT : accept() returns a new socket
    AWAITING_CONNECT --> AWAITING_CONNECT : invalid or taken alias / ERROR (non-fatal)
    AWAITING_CONNECT --> ACTIVE : valid CONNECT / player registered, or held seat resumed (T23)
    AWAITING_CONNECT --> CLOSED : ROOM_FULL, or peer leaves before joining
    ACTIVE --> ACTIVE : complete frame / dispatch to game engine
    ACTIVE --> APP_QUIT : DISCONNECT frame
    ACTIVE --> TCP_FIN : recv() returns b""
    ACTIVE --> TCP_RST : ConnectionResetError, BrokenPipeError, TimeoutError
    ACTIVE --> SERVER_CLOSE : turn timeout, fatal error, shutdown, or replaced by a reconnect
    APP_QUIT --> TEARDOWN : reason DISCONNECT
    TCP_FIN --> TEARDOWN : reason CONNECTION_LOST
    TCP_RST --> TEARDOWN : reason CONNECTION_LOST
    SERVER_CLOSE --> TEARDOWN : fatal ERROR sent, shutdown(SHUT_RDWR)
    TEARDOWN --> CLOSED : CLIENT_DISCONNECTED to engine, close()
    CLOSED --> [*]
```

| Lifecycle state | Meaning |
|---|---|
| `AWAITING_CONNECT` | Socket accepted, not yet a player. Only `CONNECT` or `DISCONNECT` is accepted. |
| `ACTIVE` | Registered player, either newly registered or re-attached to a held seat (T23). Complete frames are dispatched to the game engine. |
| Graceful quit | Application-layer disconnect: the client said goodbye with `DISCONNECT`. |
| Orderly close | Transport-layer teardown: `recv()` returned `b""` after the peer's FIN (§5.2). |
| Abrupt drop | RST or a socket exception from `recv()` / `sendall()` (§5.3). The client's Ctrl-C produces an RST on purpose (`SO_LINGER` 0). |
| Server-initiated close | The server ends the connection: it sends a fatal `ERROR`, then `shutdown(SHUT_RDWR)`. A stale connection replaced by an authenticated reconnect (§2.2) is also shut down this way, without an `ERROR`. |
| `TEARDOWN` | Runs exactly once, whatever the cause: notify the engine and close the socket. The engine then frees the alias, or, for a drop during a game (T22), holds the seat for a reconnect. |
| `CLOSED` | Socket closed; the reader thread or handler exits. |

**Server-initiated teardown** (turn timeout, fatal error, shutdown) sends the fatal `ERROR` and then calls `sock.shutdown(socket.SHUT_RDWR)`. This sends FIN *after* the `ERROR`, so the client can still read it, and it makes the session's blocked `recv()` return `b""`. The session loop then runs its normal EOF cleanup and `close()`. Nothing else closes a socket that another thread is reading.

### 5.5 Reference Session Loop (Python)

This combines framing (B§2.6), the EOF rule (§5.2), and exception handling (§5.3). It is the only place a client socket is read and closed.

```python
import logging
import socket

from framing import FrameReader, FrameTooLarge   # blueprint §2.6

logger = logging.getLogger("server")


def client_session(sock: socket.socket, room) -> None:
    """Socket lifecycle for one client (§5.4): read frames, feed the FSM, clean up once."""
    reader = FrameReader()
    reason = "CONNECTION_LOST"                    # default for EOF, RST, and socket errors
    try:
        while True:
            data = sock.recv(4096)
            if not data:                          # EOF rule: b"" means the peer sent FIN
                logger.info("EOF from %s", room.alias_of(sock))
                break                             # never keep looping on b"" (100% CPU)
            for line in reader.feed(data):        # 0, 1, or many frames per recv() (blueprint §2.2)
                if room.dispatch(sock, line) == "QUIT":   # client sent DISCONNECT
                    reason = "DISCONNECT"
                    return
    except FrameTooLarge:
        room.send_fatal_error(sock, "FRAME_TOO_LARGE")
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError) as e:
        logger.warning("Connection to %s lost abruptly: %r", room.alias_of(sock), e)
    except OSError as e:                          # any other socket-level failure
        logger.warning("Socket error from %s: %r", room.alias_of(sock), e)
    finally:
        room.client_disconnected(sock, reason)    # FSM event CLIENT_DISCONNECTED; no-op if repeated
        sock.close()
```

`room.client_disconnected()` is **idempotent**. After a turn timeout (T13) the engine has already removed P, so the call that the session loop makes after `shutdown(SHUT_RDWR)` wakes it does nothing. The same holds after a stale-connection takeover (§2.2): the engine detached the old socket before shutting it down. When that socket's session thread wakes and reports it, nothing happens.

This loop was tested against: a FIN after a partial frame (the complete frame is processed and the partial one is dropped), a `DISCONNECT` message, an oversized frame, a real TCP RST (`SO_LINGER` 0), and a server-side `shutdown(SHUT_RDWR)` (the reader wakes, and the client still receives the final `ERROR` before EOF).

### 5.6 Disconnect Outcomes by State

| Engine state when P leaves | Transition | What Q receives | Scores |
|---|---|---|---|
| P never registered | — | nothing | — |
| `WAITING_FOR_PLAYERS` | T4 | nothing (no Q) | — |
| `PLAYER_TURN`, P sent `DISCONNECT` (typed `quit`), timed out, or hit a fatal protocol error | T12 or T13 → T14 → T18 | `GAME_OVER` (`FORFEIT`, `forfeit_reason`), then `LOBBY_WAIT` | Q +1 |
| `PLAYER_TURN`, P's connection dropped (FIN, RST, socket error, failed send) | T22 | `STATE_UPDATE` with `waiting_for` = P (game paused, board unchanged) | unchanged, held in memory |
| … then P connects again with the same alias and session token within 60 s | T23 | `STATE_RESUME` (P gets its own `STATE_RESUME` first) | unchanged |
| … or P does not come back in time | T24 → T14 → T18 | `GAME_OVER` (`FORFEIT`, `CONNECTION_LOST`), then `LOBBY_WAIT` | Q +1 |
| `WAITING_FOR_RECONNECT`, Q leaves too | T25 → T19 | — | match discarded |
| `GAME_OVER` (between games) | T16 → T18 | `LOBBY_WAIT` | unchanged |
| Both players leave | If the first one drops, the game pauses (T22) and the second departure abandons it (T25 → T19). If the first one quits with `DISCONNECT`, the second finds the room in `WAITING_FOR_PLAYERS` → T4. | — | — |

The wire-level transcripts for the forfeit cases are in B§8.7. The paused `STATE_UPDATE` and `STATE_RESUME` formats are in the protocol blueprint (B§4).

---

## 6. Run-to-Completion Rules & Race Conditions

The engine processes **one event at a time to completion**. Sprint 2 chose threads: each event runs inside one critical section of `room.lock`, the single `threading.Lock` that guards all room data. The threads, critical sections, and locking rules are specified in [`sprint_2_concurrency.md`](sprint_2_concurrency.md#4-thread-safety--lock-acquisition-strategy).

1. **Atomic events.** An event and every transient state it passes through (`GAME_START`, `EVALUATE_MOVE`, `CHECK_WIN_DRAW`, `CLEANUP`, and the forfeit path through `GAME_OVER`) complete before the next event is looked at. Clients therefore never see a half-applied move. Pausing (T22) and resuming (T23) are also single events: the opponent sees either the running game or the paused one, never a mix.
2. **Idempotent disconnects.** `CLIENT_DISCONNECTED` for a player who is no longer registered does nothing. This includes a socket that a reconnect has already replaced (§2.2).
3. **Deferred send failures.** A send that fails during a transition queues `CLIENT_DISCONNECTED` for that player. The queued event runs after the current one completes (§5.3).
4. **Timers post events.** A timer never changes room data directly. It posts `TURN_TIMEOUT`, `NEXT_GAME_TIMER`, or `RECONNECT_TIMEOUT`, which is handled like any other event. A timer that fires after it was canceled is ignored, because it checks that its game and state are still current.

Race outcomes that follow from these rules:

| Race | Outcome |
|---|---|
| P's winning `MOVE` and P's EOF arrive together | Whichever is handled first wins. If the move is first, the game ends as `WIN`, and the EOF in `GAME_OVER` is T16 (not a forfeit). If the EOF is first, the game pauses (T22) and the move is never read; P can reconnect and play it again. |
| P disconnects just as `next_game_timer` fires | If the disconnect is first, T16 cancels the next game. If the timer is first, the new game starts, and the disconnect pauses it (T22) if the connection dropped, or forfeits it (T12) if P sent `DISCONNECT`. |
| `TURN_TIMEOUT` and a late valid `MOVE` from P | If the timeout is first, P is removed (T13) and the move is never processed. If the move is first, it is accepted and the timer restarts for Q. |
| P reconnects just as `reconnect_timer` fires | If the `CONNECT` is first, T23 resumes the game and cancels the timer; the late callback sees an old generation and does nothing. If the timer is first, P forfeits (T24 → T18). P's `CONNECT` then finds Q alone in the lobby, and P joins a new match as Player 2 (T3). |
| P reconnects before the server has noticed the drop | The old socket still looks connected, for example because its RST was lost on the impaired link. If the `CONNECT` carries P's session token, the old socket is shut down and T22 + T23 run in one event (§2.2); without the token it gets `ROOM_FULL` (T20). If nobody reconnects, the server's keepalive probe gets an RST from P's host within seconds, which raises `ConnectionResetError` and runs T22. |
| Q leaves while the game is paused | T25: the match is abandoned, `reconnect_timer` is canceled, and the room resets (T19). A later `CONNECT` from P is an ordinary registration. |
| Both players disconnect at once | If both connections drop, the first pauses the game (T22) and the second abandons it (T25 → T19). If both quit with `DISCONNECT`, the first is a forfeit with no one left to notify and the second is T4 in an empty lobby. The room resets. |

---

## 7. Revision History

| Version | Date | Changes |
|---|---|---|
| 1.0 | 2026-10-04 | Initial FSM specification. The game engine diagram follows the course example (`INIT` → `WAITING_FOR_PLAYERS` → `GAME_START` → `PLAYER_TURN` ⇄ `EVALUATE_MOVE` → `GAME_OVER` → `CLEANUP`) with `CHECK_WIN_DRAW` added. Includes the T1–T21 transition table, the move evaluation diagram, connection termination handling (EOF rule, socket exceptions), the socket lifecycle diagram, and a tested reference session loop. |
| 1.1 | 2026-10-18 | §6 now references the Sprint 2 concurrency model (`concurrency_design.md`). No state or transition changes. |
| 1.2 | 2026-12-06 | Sprint 5 stateful reconnection:<br>• New waiting state `WAITING_FOR_RECONNECT`, player status `TEMPORARILY_DISCONNECTED`, the `RECONNECT_TIMEOUT` event and `reconnect_timer` (§1).<br>• Transitions T22–T25 and the stale-connection takeover (§2.2), and §3.9.<br>• A dropped connection mid-game now pauses the game for 60 s instead of forfeiting (§5.1, §5.6). A graceful `DISCONNECT`, a turn timeout, and a fatal protocol error are still forfeits.<br>• New races (§6).<br>• File renamed from `docs/fsm_specification.md` to `sprint_1_fsm.md`. |
