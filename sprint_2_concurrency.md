# Server Concurrency Architecture & Game Behavior Design

| | |
|---|---|
| **Project** | CS 457 Networked Tic-Tac-Toe |
| **Author** | Evan Lira |
| **Sprint** | 2: Game Behavior & Server Concurrency Architecture (updated in Sprint 5) |
| **Version** | 1.1 (implements protocol version 1.3) |
| **Last updated** | 2026-12-06 |
| **File** | `sprint_2_concurrency.md` (renamed from `docs/concurrency_design.md` for the final documentation package) |
| **Concurrency model** | **Option A: multi-threading.** One worker thread per client socket, plus one `threading.Lock` guarding all shared game state. |
| **Companion documents** | [`sprint_1_protocol.md`](sprint_1_protocol.md) · [`sprint_1_fsm.md`](sprint_1_fsm.md) · [`docs/ai_prompts.md`](docs/ai_prompts.md) |

This document specifies how the server handles several client connections at the same time without blocking, how shared game state is kept consistent across threads, and how moves, turn switches, and scores are broadcast to both clients. The wire protocol and the state machine from Sprint 1 are unchanged. References written as **B§n** point to [`sprint_1_protocol.md`](sprint_1_protocol.md), and **F§n** / **T*n*** to [`sprint_1_fsm.md`](sprint_1_fsm.md).

**Sprint 5 addition:** a dropped connection no longer ends the game. The game is held in memory for a 60 s reconnect grace period (F§3.9, transitions T22–T25). This adds one more timer and one more critical section to the same single-lock design. §8 explains how the pause and the resume stay atomic.

---

## Contents

1. [Overview](#1-overview)
2. [Concurrency Model Selection](#2-concurrency-model-selection)
3. [Thread Architecture & Connection Lifecycle](#3-thread-architecture--connection-lifecycle)
4. [Thread Safety & Lock Acquisition Strategy](#4-thread-safety--lock-acquisition-strategy)
5. [Client State & Turn Synchronization](#5-client-state--turn-synchronization)
6. [Score & Leaderboard Synchronization](#6-score--leaderboard-synchronization)
7. [Synchronous Broadcast Mechanism](#7-synchronous-broadcast-mechanism)
8. [Stateful Disconnect & Reconnect (Sprint 5)](#8-stateful-disconnect--reconnect-sprint-5)
9. [Revision History](#9-revision-history)

### Sprint 2 Requirements Traceability

| Requirement | Where it is met |
|---|---|
| **Rubric 1** Concurrency model and the complete connection lifecycle: accept → registration → active game loop servicing → teardown | [§2](#2-concurrency-model-selection), [§3](#3-thread-architecture--connection-lifecycle) |
| **Rubric 2** Shared resources, race-condition prevention, exact `threading.Lock` acquire/release patterns | [§4](#4-thread-safety--lock-acquisition-strategy) |
| **Rubric 3** Mermaid `sequenceDiagram` embedded in this file | [§3.4](#34-connection-lifecycle-sequence-diagram), [§4.7](#47-race-condition-sequence-diagram), [§5.1](#51-move-round-trip-sequence-diagram), [§6.3](#63-round-completion--score-broadcast-sequence-diagram) |
| **Rubric 4** Move request → turn and legality validation → state mutation → broadcast `STATE_UPDATE` to all clients → score sync, with `alt`/`else` for invalid and out-of-turn moves | [§5](#5-client-state--turn-synchronization), [§6](#6-score--leaderboard-synchronization), [§7](#7-synchronous-broadcast-mechanism) |
| At least 2 simultaneous clients without blocking the server main loop | [§2.3](#23-why-the-server-never-blocks), [§2.4](#24-multi-client-capacity-planning) |
| Turn enforcement prevents out-of-turn moves from corrupting game state | [§5.3](#53-turn-enforcement), [§4.6](#46-race-conditions-and-how-they-are-prevented) |
| Broadcast guarantees both clients receive state updates synchronously | [§7](#7-synchronous-broadcast-mechanism) |
| **Sprint 5** Server keeps the game state when a client drops, and re-attaches the returning client without state loss | [§8](#8-stateful-disconnect--reconnect-sprint-5) |

---

## 1. Overview

- **One server process, one game room, two player slots** (B§1). Clients connect over TCP to `server.lira.edu:5457`.
- **Server-authoritative.** The board, the turn, and the scores exist only in server memory. Clients send intents (`CONNECT`, `MOVE`, `DISCONNECT`) and draw whatever the server broadcasts.
- **Goal of this design:** serve both players, and any extra connection attempts, at the same time. No single slow, silent, or disconnected client may block the accept loop or the other player, and no interleaving of events may corrupt game state.

---

## 2. Concurrency Model Selection

### 2.1 Decision

**Option A: multi-threading with `threading.Thread`.** Each accepted client socket gets a dedicated worker (session) thread that blocks on `recv()` for that socket alone. All shared game state lives in a single `Room` object guarded by **one `threading.Lock`** (`room.lock`).

### 2.2 Options Considered

| Criterion | **Option A: thread per client + `threading.Lock`** (chosen) | Option B: `selectors` event loop (single thread, non-blocking) |
|---|---|---|
| Fit with Sprint 1 design | The tested session loop (F§5.5) is a blocking `recv()` loop and runs unchanged in a thread | The session loop would have to be rewritten as non-blocking callbacks |
| Partial sends | `sendall()` in blocking mode always sends the whole frame | `send()` may write part of a frame. Needs per-socket output buffers and `EVENT_WRITE` handling. |
| Timers (60 s turn, 5 s next game) | `threading.Timer` posts an event | Must compute the `select()` timeout from a timer heap |
| Shared state safety | Needs an explicit lock (§4) | Safe by construction: only one thread runs |
| Scale | One thread per connection. Fine for 2 players plus a few rejected connections (§2.4). | Scales to thousands of sockets, which is not needed here |
| Debuggability | Each client's flow is linear, top-to-bottom code | Control flow is split across callbacks |

The room never holds more than two players, so Option B's scalability brings no benefit, while its partial-send and timer handling add the most complexity. Option A keeps each client's logic linear, and the one lock it requires is analyzed in §4.

### 2.3 Why the Server Never Blocks

- **The main thread only calls `accept()`.** It never reads from a client socket. After each `accept()` it spawns a session thread and returns to `accept()` at once, so a new client is always admitted no matter what existing clients are doing.
- **Each `recv()` blocks only its own thread.** A player who is thinking, silent, or whose CML node is powered off stalls only their own session thread. The other player's thread keeps receiving and being served. CPython releases the GIL during blocking socket calls, so a blocked `recv()` does not stall other threads.
- **The lock is never held while waiting for the network** (§4.5 rule R2). It is acquired only after a complete frame has arrived, and held only for validation, state change, and the broadcast (tens of microseconds). A thread waiting for the lock therefore waits at most one short critical section.

### 2.4 Multi-Client Capacity Planning

| Thread | How many | Lifetime |
|---|---|---|
| Main thread (accept loop) | 1 | Whole server run |
| Session threads for registered players | ≤ 2 | One connection |
| Session threads for other connections (waiting to send `CONNECT`, retrying a taken alias, or about to get `ROOM_FULL`) | ≤ `MAX_SESSIONS` − 2 | Until they register, are rejected, or disconnect |
| Timer thread (`threading.Timer`) | ≤ 1 at a time. The turn timer, the next-game timer, and the reconnect timer (Sprint 5) never run together: starting one cancels the others. | ≤ 60 s |

| Constant | Value | Purpose |
|---|---|---|
| `listen()` backlog | 8 | Connections queued by the kernel while the main thread is between `accept()` calls |
| `MAX_SESSIONS` | 8 | Upper bound on live session threads. Over the limit, the accept loop sends `ERROR ROOM_FULL` (fatal) and closes the socket itself, without spawning a thread. |

Worst case is 1 + 8 + 1 = 10 threads. Each idle thread costs only its stack and a blocked system call, which is negligible on the CML server node.

---

## 3. Thread Architecture & Connection Lifecycle

### 3.1 Threads and What They Own

```mermaid
flowchart LR
    L[(Listening socket<br/>0.0.0.0:5457)] --> M[Main thread<br/>accept loop]
    M -- "spawn per accepted socket" --> SA[Session thread A<br/>recv loop: Alice]
    M -- "spawn per accepted socket" --> SB[Session thread B<br/>recv loop: Bob]
    SA -- "with room.lock" --> R{{Room<br/>board, turn, players,<br/>scores, timers}}
    SB -- "with room.lock" --> R
    TM[Timer thread<br/>turn / next game / reconnect] -- "with room.lock" --> R
    R -- "sendall() under room.lock" --> CA((Client A socket))
    R -- "sendall() under room.lock" --> CB((Client B socket))
```

| Thread | Owns (only this thread touches it) | Touches shared state? |
|---|---|---|
| **Main** | The listening socket; the `accept()` loop; spawning session threads; Ctrl-C handling | Briefly, under `room.lock`: admission count (CS0) and shutdown (CS5) |
| **Session** (one per client socket) | The **receive side** of its socket, its `FrameReader` buffer, and the socket's `close()` | Under `room.lock`: once per complete frame (CS1) and once at teardown (CS2) |
| **Timer** | Nothing | Under `room.lock`: turn timeout (CS3), next game (CS4), or reconnect grace period over (CS8) |

The **send side** of every client socket is shared, because any thread may broadcast to both players. It is used only while holding `room.lock` (§7).

### 3.2 Connection Lifecycle Stages

| # | Stage | Thread | Lock | What happens | FSM |
|---|---|---|---|---|---|
| 1 | **Startup** | Main | — | `socket()`, `setsockopt(SO_REUSEADDR)`, `bind(("0.0.0.0", 5457))`, `listen(8)`, create `Room` | T1 |
| 2 | **Listening socket accept** | Main | CS0 (µs) | `accept()` returns `(conn, addr)`. Admission check against `MAX_SESSIONS`. Set `TCP_NODELAY` (small interactive frames). Start a daemon thread `session-<ip>:<port>` running `client_session(conn, room)` (F§5.5). The main thread **returns to `accept()` immediately**. | — |
| 3 | **Client registration** | Session | CS1 | The session thread `recv()`s **without** the lock and feeds `FrameReader`. The first complete `CONNECT` frame is dispatched under the lock: alias validated, then registered as `PLAYER_1` (`LOBBY_WAIT`) or `PLAYER_2` (`GAME_START` + `STATE_UPDATE` to both). An invalid or taken alias gets a non-fatal `ERROR` and the client may retry; a full room gets fatal `ROOM_FULL`. **Sprint 5:** while the game waits for a dropped player, a `CONNECT` with that player's alias re-attaches this new socket to the held seat, and `STATE_RESUME` goes to both players (§8). | T2, T3, T5, T20, T23 |
| 4 | **Active game loop servicing** | Session | CS1 per frame | Loop: `recv()` (no lock) → `FrameReader.feed()` (thread-local) → for each complete frame, acquire `room.lock` → validate (B§5.2) → transition → broadcast → release. Then back to `recv()`. | T6–T11, T15 |
| 5 | **Timers** | Timer | CS3 / CS4 / CS8 | `threading.Timer` fires and calls `room.on_turn_timeout(gen)`, `room.on_next_game(gen)`, or `room.on_reconnect_timeout(gen)`. The method acquires the lock and runs the transition only if `gen` is still current. | T13, T17, T24 |
| 6 | **Client socket teardown** | Session | CS2 | Triggered by a `DISCONNECT` frame, EOF (`recv()` returns `b""`), `ConnectionResetError`/`BrokenPipeError`/`TimeoutError`, or a server-initiated `shutdown(SHUT_RDWR)` (F§5.1). The `finally:` block calls `room.client_disconnected(sock, reason)` under the lock, then `sock.close()` **outside** the lock, and the thread exits. Under the lock:<br>• a `DISCONNECT` forfeits (`GAME_OVER` and `LOBBY_WAIT` to the opponent, slot freed);<br>• in a running game, a dropped connection (EOF or RST) instead **pauses the game and holds the seat** (T22).<br>The paused game does not belong to this thread: a later reconnect gets a new session thread. | T4, T12, T14, T16, T18, T22, T25 |
| 7 | **Server shutdown** | Main | CS5 | Ctrl-C (`KeyboardInterrupt`) → `room.shutdown()`: cancel timers, send `ERROR SERVER_SHUTDOWN` to every registered client, `shutdown(SHUT_RDWR)` each socket (which wakes its session thread with EOF). Release the lock, **then** `join()` the session threads (2 s timeout) and close the listening socket. | T21 |

### 3.3 Main Accept Loop (reference pattern)

```python
import socket
import threading

DEFAULT_PORT = 5457
MAX_SESSIONS = 8


def serve(port: int = DEFAULT_PORT) -> None:
    room = Room()                                       # all shared state (§4.1)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", port))
    listener.listen(8)
    try:
        while True:
            conn, addr = listener.accept()              # the ONLY place the main thread blocks
            if not room.admit(conn):                    # CS0; over MAX_SESSIONS -> ROOM_FULL, closed
                continue
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=client_session,     # F§5.5 session loop, one per client
                             args=(conn, room),
                             name=f"session-{addr[0]}:{addr[1]}",
                             daemon=True).start()       # returns at once; back to accept()
    except KeyboardInterrupt:
        room.shutdown()                                 # CS5 (§4.4)
    finally:
        listener.close()
```

### 3.4 Connection Lifecycle Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice)
    participant M as Main thread (accept loop)
    participant TA as Session thread A
    participant R as Room (room.lock)
    participant TB as Session thread B
    actor C2 as Client 2 (Bob)

    C1->>M: TCP connect to port 5457
    M->>TA: accept(), admit, spawn session thread A
    Note over M: back to accept() at once
    C1->>TA: CONNECT (player_id Alice)
    TA->>R: dispatch() acquires room.lock
    Note over R: register Alice as PLAYER_1 (X)
    R-->>C1: LOBBY_WAIT
    Note over R: release room.lock
    C2->>M: TCP connect to port 5457
    M->>TB: accept(), admit, spawn session thread B
    C2->>TB: CONNECT (player_id Bob)
    TB->>R: dispatch() acquires room.lock
    Note over R: register Bob as PLAYER_2 (O), start game 1
    R-->>C1: GAME_START (your_role PLAYER_1)
    R-->>C2: GAME_START (your_role PLAYER_2)
    R-->>C1: STATE_UPDATE (empty board, turn, scores 0-0)
    R-->>C2: STATE_UPDATE (empty board, turn, scores 0-0)
    Note over R: release room.lock
    loop Active game loop servicing
        C1->>TA: MOVE frame (recv runs without the lock)
        TA->>R: dispatch() under room.lock, see section 5
        R-->>C1: STATE_UPDATE
        R-->>C2: STATE_UPDATE
    end
    C2->>TB: DISCONNECT (Bob typed quit)
    TB->>R: client_disconnected(Bob) acquires room.lock
    Note over R: Alice wins by forfeit, scores Alice 1 - Bob 0, reset match
    Note over TB,R: An EOF or RST here would pause the game for a reconnect instead (section 8)
    R-->>C1: GAME_OVER (FORFEIT, winner Alice)
    R-->>C1: LOBBY_WAIT (Alice is now PLAYER_1 of a new match)
    Note over R: release room.lock
    TB->>TB: sock.close() outside the lock, thread exits
```

---

## 4. Thread Safety & Lock Acquisition Strategy

### 4.1 Shared Resources

Every resource below can be read or written by more than one thread. All of them are fields of the single `Room` object, and all are guarded by `room.lock`.

| # | Shared resource | Python representation | Written by (thread · transition) | Read by | Guard |
|---|---|---|---|---|---|
| 1 | **Game board matrix** | `room.board: list[list[str]]` (3×3 of `"X"`, `"O"`, `"-"`) | Session · T8 (place symbol); session/timer · T5 (reset) | Every `STATE_UPDATE` build, win/draw check | `room.lock` |
| 2 | **Active turn state** | `room.current_turn`, `room.first_turn`, `room.move_number`, `room.game_number`, `room.state` (FSM state enum, including `WAITING_FOR_RECONNECT`) | Session · T5–T11, T22, T23; timer · T13, T17, T24 | Turn check (§5.3), every broadcast | `room.lock` |
| 3 | **Connected client socket list** | `room.players: {"PLAYER_1": Player or None, "PLAYER_2": ...}`, where `Player` = alias, symbol, socket, `status`. While a player is `TEMPORARILY_DISCONNECTED`, the seat stays in `players` with `sock = None`. Plus `room.by_sock: {socket: Player}` (connected players only). | Session · T2, T3, T4, T12, T16, T18, T22, T23, T25; timer · T13, T24 | Every send/broadcast, alias lookup | `room.lock` |
| 4 | **Round scores** | `room.scores: {alias: int}`, `room.draws: int` | Session · T10, T11, T12; timer · T13, T24; cleanup · T18 | `STATE_UPDATE`, `GAME_OVER`, `STATE_RESUME` | `room.lock` |
| 5 | **Timers** | `room.turn_timer`, `room.next_game_timer`, `room.reconnect_timer`, and `room.timer_gen`, which covers all three timers | Any thread that starts or cancels a timer | Timer callbacks (staleness check) | `room.lock` |
| 6 | **Socket send side** | `player.sock.sendall()` on each client socket | Any thread that broadcasts | — | `room.lock` (prevents interleaved frames, §7) |
| 7 | **Deferred departures** | `room.pending_departures: list[socket]` | `_send()` when a send fails | `_drain_departures()` | `room.lock` |
| 8 | **Session count** | `room.session_count: int` | Main (admission) and session (exit) | Admission check | `room.lock` |

**Thread-confined, so no lock is needed:** each socket's receive side and its `FrameReader` buffer (only its session thread), the listening socket (only the main thread), and an unregistered socket that is rejected in `admit()` (no other thread knows about it).

### 4.2 Why One Coarse-Grained Lock

- **Transitions change several resources together.** An accepted move updates the board, the move count, the turn, and the turn timer, then broadcasts a snapshot of all of them. Those changes must look atomic to every other thread. Separate per-resource locks would require taking several locks at once, which brings lock ordering, deadlock risk, and the chance of broadcasting a half-updated snapshot.
- **Contention is negligible.** There are two players moving at human speed, and a critical section is tens of microseconds: a few dict operations, one `json.dumps()` of at most 275 bytes, and two `sendall()` calls into kernel buffers.
- **It is easy to verify.** The rule is simply "every access to a `Room` field happens inside `with room.lock`".
- **`threading.Lock`, not `RLock`.** Re-entry is never needed: public methods acquire the lock, and private `_` helpers assume it is held (§4.5). A plain `Lock` keeps that discipline explicit.

### 4.3 Critical Sections

Each public `Room` method is **exactly one** critical section: the lock is acquired at the start of the method and released when it returns or raises.

| CS | Method | Thread | Entered when | Work inside the lock | After release |
|---|---|---|---|---|---|
| CS0 | `admit(conn)` | Main | After each `accept()` | Check and increment `session_count` | Spawn the session thread, or send `ROOM_FULL` and close the unshared socket |
| CS1 | `dispatch(sock, line)` | Session | Once per complete frame | Parse and validate (B§5.2), FSM transition, broadcasts, drain departures. A `CONNECT` can resume a held seat (T23), or replace a stale connection when the `CONNECT` carries that player's session token (T22 + T23 in this one section). A wrong token for a held seat gets `RECONNECT_DENIED`. | Back to `recv()` |
| CS2 | `client_disconnected(sock, reason)` | Session (`finally:`) | Once per connection | A dropped connection mid-game pauses the game (T22); otherwise forfeit or cleanup (T4/T12/T16/T25 → T14/T18/T19). Then decrement `session_count` and drain departures. | `sock.close()`, thread exits |
| CS3 | `on_turn_timeout(gen)` | Timer | 60 s after a turn starts | Staleness check, then T13 → T14 → T18 | Timer thread exits |
| CS4 | `on_next_game(gen)` | Timer | 5 s after a win/draw `GAME_OVER` | Staleness check, then T17 → T5 | Timer thread exits |
| CS5 | `shutdown()` | Main | Ctrl-C | T21: cancel timers, fatal `ERROR` + `shutdown(SHUT_RDWR)` to each player | `join()` session threads, close listener |
| CS6 | `send_fatal_error(sock, code)` | Session | `FrameTooLarge` | Fatal `ERROR` to that socket + `shutdown(SHUT_RDWR)`, then the departure with **no grace period** (a running game is a forfeit, T12) | Session loop's `finally:` runs CS2, which is then a no-op |
| CS7 | `alias_of(sock)` | Session (logging) | Logging a disconnect | Read `by_sock` | — |
| CS8 | `on_reconnect_timeout(gen)` | Timer | 60 s after a drop paused the game (Sprint 5) | Staleness check (`gen` current and state still `WAITING_FOR_RECONNECT`), then T24 → T14 → T18 | Timer thread exits |

### 4.4 Acquisition / Release Patterns (reference code)

```python
import socket
import threading


class Room:
    """All shared game state. Every field below is guarded by self.lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = State.WAITING_FOR_PLAYERS
        self.board = [["-"] * 3 for _ in range(3)]          # 1. game board matrix
        self.current_turn = None                             # 2. active turn state
        self.first_turn, self.move_number, self.game_number = None, 0, 0
        self.players = {"PLAYER_1": None, "PLAYER_2": None}  # 3. connected client list
        self.by_sock = {}
        self.scores, self.draws = {}, 0                      # 4. round scores
        self.turn_timer = self.next_game_timer = None        # 5. timers
        self.reconnect_timer = None                          #    (Sprint 5: seat held after a drop)
        self.timer_gen = 0
        self.pending_departures = []                         # 7. deferred departures
        self.session_count = 0                               # 8. live session threads

    # ---- Public entry points: each one is exactly one critical section ----

    def dispatch(self, sock, line):                          # CS1, session thread
        with self.lock:                                      # acquire; released on return/raise
            result = self._handle_frame(sock, line)          # validate + transition + broadcast
            self._drain_departures()
            return result                                    # "QUIT" after DISCONNECT, else None

    def client_disconnected(self, sock, reason):             # CS2, session thread (finally)
        with self.lock:
            self._depart(sock, reason)                       # no-op if already gone (F§6 rule 2)
            self._drain_departures()
            self.session_count -= 1
        # caller closes the socket AFTER the lock is released

    def on_turn_timeout(self, gen):                          # CS3, timer thread
        with self.lock:
            if gen != self.timer_gen or self.state is not State.PLAYER_TURN:
                return                                       # stale timer: do nothing (F§6 rule 4)
            self._turn_timeout()                             # T13 -> T14 -> T18
            self._drain_departures()

    def on_reconnect_timeout(self, gen):                     # CS8, timer thread (Sprint 5)
        with self.lock:
            if (gen != self.timer_gen
                    or self.state is not State.WAITING_FOR_RECONNECT):
                return                                       # player came back, or timer canceled
            dropped = self._dropped_player()                 # the TEMPORARILY_DISCONNECTED seat
            self.players[dropped.role] = None
            self._forfeit(dropped, "CONNECTION_LOST")        # T24 -> T14 -> T18
            self._drain_departures()

    def shutdown(self):                                      # CS5, main thread
        with self.lock:
            self._cancel_timers()
            self._fatal_to_all("SERVER_SHUTDOWN", "Server is shutting down.")   # T21
        for t in threading.enumerate():                      # join only AFTER releasing the lock:
            if t.name.startswith("session-"):                # sessions need it for CS2
                t.join(timeout=2)

    # ---- Private helpers: caller MUST already hold self.lock ----

    def _start_turn_timer(self):
        self._cancel_timers()
        self.timer_gen += 1                                  # invalidates any older timer
        self.turn_timer = threading.Timer(TURN_TIMEOUT_S, self.on_turn_timeout,
                                          args=(self.timer_gen,))
        self.turn_timer.daemon = True
        self.turn_timer.start()                              # cancel()/start() never block

    def _drain_departures(self):
        while self.pending_departures:                       # a departure may queue another
            sock = self.pending_departures.pop(0)
            self._depart(sock, "CONNECTION_LOST")
            try:
                sock.shutdown(socket.SHUT_RDWR)              # wake its session thread (F§5.4)
            except OSError:
                pass                                         # already dead
```

The next-game timer (`on_next_game`, CS4) follows the same pattern as `on_turn_timeout`. `_send()` and `_broadcast()` are in §7.

### 4.5 Locking Rules

| Rule | Statement | Why |
|---|---|---|
| **R1** | Every read or write of a `Room` field happens inside `with room.lock`. | No torn reads, no lost updates |
| **R2** | The lock is **never held across `recv()`**. A session thread acquires it only after `FrameReader` has produced a complete frame. | A silent client must never block other threads (§2.3) |
| **R3** | Every `sendall()` to a client socket happens **inside** the lock. | Frames from two threads can never interleave on one socket, and broadcasts reach both clients in the same order (§7) |
| **R4** | There is one lock, and it is never re-acquired by its holder: public methods lock, private `_` methods never call public ones. Never `join()` a thread or wait on an event while holding the lock. | No deadlock is possible: no lock ordering, no self-deadlock, no wait-for cycle |
| **R5** | Timers carry a generation number (`timer_gen`). A callback that wakes up with an old number does nothing. One counter covers the turn, next-game, and reconnect timers. | A canceled timer that fires anyway cannot end a newer turn, or a game that has already resumed |
| **R6** | Only a socket's own session thread calls `recv()` or `close()` on it. Other threads end a connection with `shutdown(SHUT_RDWR)`. | No thread ever reads from, or closes, a socket that another thread is using |
| **R7** | A broadcast is serialized **once**, and the same `bytes` object goes to every client. | Both clients receive identical state |

### 4.6 Race Conditions and How They Are Prevented

| Race (two threads at once) | What would go wrong without the lock | How it is prevented |
|---|---|---|
| Alice's `MOVE` (thread A) and Bob's `MOVE` (thread B) arrive together | Both read `current_turn` before either updates it, so two symbols are placed in one turn, or one move overwrites the other's cell | The turn check, cell check, placement, and turn switch are one critical section (check-then-act is atomic, §5.3). The second thread sees the updated turn and board. |
| Valid `MOVE` vs. turn timer firing | Move accepted **and** player forfeited, so the scores and the board disagree | Both are critical sections. Whichever runs first wins: if the move is first, the timer is re-armed with a new `timer_gen` and the old callback is ignored (R5). |
| Two threads broadcasting at once (e.g. a move and the next-game timer) | Bytes of two frames interleave on one socket, breaking `\n` framing, or the two clients see updates in different orders | All sends happen under the lock (R3), so each broadcast completes on both sockets before another starts |
| Score update vs. `STATE_UPDATE` build | `scores[alias] += 1` is a read-modify-write and can lose an update, or a broadcast shows the old score | The score change and the broadcast are in the same critical section |
| Two clients `CONNECT` with the same alias, or a third client `CONNECT`s while the second registers | Two players named `Alice`, or three players in a two-slot room | The alias check, slot check, and registration are one critical section (T2/T3/T20) |
| Disconnect vs. move vs. next-game timer | Forfeit counted twice, or a game started with a departed player | Run-to-completion with idempotent `CLIENT_DISCONNECTED` (F§6) |
| Send failure in the middle of a broadcast | Exception escapes and the other client never gets the update | `_send()` catches `OSError`, the broadcast continues to the other client, and the dead socket is handled afterwards by `_drain_departures()` (§7) |
| The returning player's `CONNECT` (new session thread) and the reconnect timer firing (timer thread) | The player is re-attached **and** forfeited, so a resumed game has an empty seat | Both are critical sections. If `CONNECT` runs first, T23 cancels the timer and bumps `timer_gen`, so the late callback is ignored (R5). If the timer runs first, the seat is gone and the `CONNECT` is an ordinary registration. |
| The old session thread reporting a drop and the new session thread resuming the same player | The new socket is detached again, or the game is paused after it resumed | The old socket is removed from `by_sock` when its drop is handled (T22) or when an authenticated reconnect replaces it. The old thread's `client_disconnected()` then finds no player and does nothing (F§6 rule 2). |

### 4.7 Race Condition Sequence Diagram

Bob sends a `MOVE` while it is Alice's turn, at the same moment Alice sends hers. The lock serializes the two threads, so state is never corrupted.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice, X)
    participant TA as Session thread A
    participant R as Room (room.lock)
    participant TB as Session thread B
    actor C2 as Client 2 (Bob, O)

    Note over R: current_turn is Alice
    par Both frames arrive at the same time
        C1->>TA: MOVE (row 1, col 1)
    and
        C2->>TB: MOVE (row 0, col 0)
    end
    TB->>R: room.lock acquired first by thread B
    TA->>R: room.lock busy, thread A waits
    Note over R: Is Bob current_turn? No
    R-->>C2: ERROR NOT_YOUR_TURN (fatal false)
    Note over R: board and turn unchanged
    TB->>R: room.lock released
    Note over TA,R: thread A now acquires room.lock
    Note over R: Is Alice current_turn? Yes. Cell (1,1) empty? Yes
    Note over R: board[1][1] = X, current_turn = Bob
    R-->>C1: STATE_UPDATE (turn Bob)
    R-->>C2: STATE_UPDATE (turn Bob)
    TA->>R: room.lock released
```

If thread A had won the lock instead, Alice's move would be applied first. Bob's frame would then be checked against the **new** state, where it is Bob's turn, and accepted only if `(0,0)` is legal. Either way, every move is checked against the latest state and applied by exactly one thread at a time.

---

## 5. Client State & Turn Synchronization

### 5.1 Move Round-Trip Sequence Diagram

The message flow when Player 1 makes a move, including every branch.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice, Player 1, X)
    participant S as Game Server (session thread + room.lock)
    actor C2 as Client 2 (Bob, Player 2, O)

    C1->>S: MOVE (row 0, col 2)
    Note over S: FrameReader yields one complete frame, then acquire room.lock
    Note over S: Validate: well-formed? Alice is current_turn? row and col in 0-2? cell is "-"?
    alt Valid move
        Note over S: State mutation: board[0][2] = X, move_number + 1, check win and draw
        alt No win, no draw
            Note over S: current_turn = Bob, restart turn timer
            rect rgba(0, 120, 255, 0.12)
                S-->>C1: STATE_UPDATE (board, turn Bob, scores Alice 0 - Bob 0)
                S-->>C2: STATE_UPDATE (board, turn Bob, scores Alice 0 - Bob 0)
            end
        else Three in a row (Alice wins the round)
            Note over S: scores[Alice] + 1, stop turn timer
            rect rgba(0, 120, 255, 0.12)
                S-->>C1: STATE_UPDATE (final board, turn null, scores Alice 1 - Bob 0)
                S-->>C2: STATE_UPDATE (final board, turn null, scores Alice 1 - Bob 0)
                S-->>C1: GAME_OVER (WIN, winner Alice, final scores, next game in 5 s)
                S-->>C2: GAME_OVER (WIN, winner Alice, final scores, next game in 5 s)
            end
        else Board full (draw)
            Note over S: draws + 1, stop turn timer
            rect rgba(0, 120, 255, 0.12)
                S-->>C1: STATE_UPDATE then GAME_OVER (DRAW, final scores)
                S-->>C2: STATE_UPDATE then GAME_OVER (DRAW, final scores)
            end
        end
    else Out-of-turn move (Alice is not current_turn)
        S-->>C1: ERROR NOT_YOUR_TURN (fatal false)
        Note over S,C2: No state change. Nothing is sent to Client 2.
    else Invalid coordinates or occupied cell
        S-->>C1: ERROR OUT_OF_BOUNDS or CELL_OCCUPIED (fatal false)
        Note over S,C2: No state change. Still Alice's turn.
    else Malformed message
        S-->>C1: ERROR MALFORMED_JSON or INVALID_FIELD (fatal false)
    end
    Note over S: release room.lock, session thread returns to recv()
```

Shaded boxes are **atomic broadcasts**: the same bytes go to both clients inside one critical section (§7).

### 5.2 Narrative

1. **Client sends the move.** Alice types `0 2`. Her client sends `MOVE` only if the latest `STATE_UPDATE` named her as `current_turn` (B§4 client behavior). The server re-checks anyway.
2. **Frame extraction without the lock.** Session thread A's `recv()` returns bytes. `FrameReader` reassembles them across fragmentation and coalescing (B§2.2) and yields one complete frame. No shared state has been touched yet.
3. **Acquire `room.lock`.** From here to step 7, no other thread can read or change the board, the turn, or the scores.
4. **Server authority validation** in the B§5.2 order: well-formed JSON and fields; sender's identity comes from the socket, never from `player_id`; room is in `PLAYER_TURN`; sender is `current_turn`; `row` and `col` are 0–2; the cell is `"-"`.
5. **Invalid → `ERROR` to the sender only.** Out-of-turn moves get `NOT_YOUR_TURN`, bad coordinates get `OUT_OF_BOUNDS` / `CELL_OCCUPIED`, and malformed frames get `MALFORMED_JSON` / `INVALID_FIELD`. The state is unchanged, the turn timer keeps running, and the session loop continues (F§4.3).
6. **Valid → state mutation, then broadcast.** Place the symbol and check for a win or draw (F§3.6). Then either switch the turn and broadcast `STATE_UPDATE`, or update the scores and broadcast the final `STATE_UPDATE` followed by `GAME_OVER`. **Both** clients receive it, including Bob, the non-active client. Bob learns it is now his turn from the same message Alice uses to redraw her board.
7. **Release `room.lock`** and return to `recv()`.

### 5.3 Turn Enforcement

The turn check and the state change are in the **same critical section**, so no other thread can change `current_turn` between the check and the write:

```python
    def _handle_move(self, player, row, col):           # inside CS1: self.lock is held
        if self.state is not State.PLAYER_TURN:          # B§5.2 step 5
            return self._error(player, "UNEXPECTED_MESSAGE", "No game in progress.")
        if player.alias != self.current_turn:            # step 7: CHECK the turn ...
            return self._error(player, "NOT_YOUR_TURN", f"It is {self.current_turn}'s turn.")
        if not (0 <= row <= 2 and 0 <= col <= 2):        # step 8
            return self._error(player, "OUT_OF_BOUNDS", "row and col must be 0, 1, or 2.")
        if self.board[row][col] != "-":                  # step 9
            return self._error(player, "CELL_OCCUPIED", f"Cell ({row},{col}) is already taken.")
        self.board[row][col] = player.symbol             # ... and ACT, under the same lock
        self.move_number += 1
        self._check_win_draw(player)                     # T9/T10/T11: switch turn or end round
```

The protections against an out-of-turn move corrupting state, all of which hold together:
- **Identity from the socket.** `player` is looked up from the socket the frame arrived on (`by_sock`). A client cannot move for its opponent by putting the opponent's alias in `player_id` (`PLAYER_ID_MISMATCH`).
- **Atomic check-then-act.** The checks above and the placement form one critical section.
- **Rejection has no side effects.** `_error()` sends to the sender only, and no field is written.
- **Stale timers are ignored** (R5), so a timeout cannot fire on a turn that has already ended.

---

## 6. Score & Leaderboard Synchronization

### 6.1 How Round Scores Are Stored in Server Memory

| Field | Type | Example after Alice wins game 1 | Created | Changed by (all under `room.lock`) | Reset |
|---|---|---|---|---|---|
| `room.scores` | `dict[str, int]`, alias → round wins | `{"Alice": 1, "Bob": 0}` | T5, first game of a match: `{P1: 0, P2: 0}` | T10 win: `scores[winner] += 1`; T12/T13/T24 forfeit: `scores[survivor] += 1` | T18 / T19 (match ends) |
| `room.draws` | `int` | `0` | T5: `0` | T11 draw: `draws += 1` | T18 / T19 |
| `room.game_number` | `int` | `1` | T5: `1` | T17 → T5: `+= 1` | T18 / T19 |

- **Lifetime: one match.** Scores live as long as the same two players stay in the match. When either leaves, `CLEANUP` resets them and the remaining player starts a new match at 0–0.
- **A dropped connection does not end the match (Sprint 5).** While the game waits for a reconnect, the scores stay in memory unchanged, and `STATE_RESUME` sends them back to both players. They reset only if the dropped player does not return in time (T24 → T18) or the match is abandoned (T25 → T19).
- **Memory only.** Nothing is written to disk. A server restart clears all scores, which is intentional for a lab game.
- **The server is the only scorekeeper.** Clients never compute scores; they display the latest values the server sent.

### 6.2 Score Broadcast Logic

1. **Every `STATE_UPDATE` carries the full scoreboard** (`scores` + `draws`, B§4.5) as a snapshot, never a delta. A client's leaderboard is always exactly the latest server state, with no client-side arithmetic and no drift.
2. **At round completion** (win or draw), inside **one** critical section:
   1. update `scores` or `draws`,
   2. broadcast the final `STATE_UPDATE` (`current_turn: null`, scores already including this round),
   3. broadcast `GAME_OVER` with the result and the **final** scores (B§4.8),
   4. start the next-game timer.

   Both clients get both messages, in the same order, before any other event can run.
3. **Next round:** after `NEXT_GAME_DELAY_S`, the timer's critical section sends `GAME_START`, then a `STATE_UPDATE` that carries the scores forward.
4. **Forfeit:** the remaining player gets `GAME_OVER (FORFEIT)` with their score already incremented, then `LOBBY_WAIT`. The scores reset afterwards.
5. **Pause and resume (Sprint 5):**
   - When a player drops, the remaining player's paused `STATE_UPDATE` still carries the full scoreboard.
   - On reconnect, `STATE_RESUME` carries the board, the turn, and the scores to **both** players, so the returning client, which lost all of its state, redraws the leaderboard from the server's copy.

Clients render the leaderboard from the latest `STATE_UPDATE` or `GAME_OVER`, e.g. `Score: Alice 1, Bob 0, Draws 0`.

### 6.3 Round Completion & Score Broadcast Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice, X)
    participant S as Game Server (room.lock)
    participant T as Next-game timer thread
    actor C2 as Client 2 (Bob, O)

    C1->>S: MOVE (row 2, col 2) completes the diagonal
    Note over S: acquire room.lock, validate, place X, win detected
    Note over S: scores[Alice] + 1, now Alice 1 - Bob 0, draws 0
    rect rgba(0, 120, 255, 0.12)
        S-->>C1: STATE_UPDATE (final board, turn null, scores Alice 1 - Bob 0)
        S-->>C2: STATE_UPDATE (final board, turn null, scores Alice 1 - Bob 0)
        S-->>C1: GAME_OVER (WIN, winner Alice, scores Alice 1 - Bob 0, next game in 5 s)
        S-->>C2: GAME_OVER (WIN, winner Alice, scores Alice 1 - Bob 0, next game in 5 s)
    end
    S->>T: start 5 s timer with current timer_gen
    Note over S: release room.lock
    Note over C1,C2: Both leaderboards now show Alice 1, Bob 0, Draws 0
    T->>S: on_next_game(gen) acquires room.lock
    Note over S: game_number 2, clear board, first turn alternates to Bob
    rect rgba(0, 120, 255, 0.12)
        S-->>C1: GAME_START (game 2, your_role PLAYER_1)
        S-->>C2: GAME_START (game 2, your_role PLAYER_2)
        S-->>C1: STATE_UPDATE (empty board, turn Bob, scores Alice 1 - Bob 0)
        S-->>C2: STATE_UPDATE (empty board, turn Bob, scores Alice 1 - Bob 0)
    end
    Note over S: release room.lock
```

The exact bytes of these messages are in B§8.5 (game 1 ends at `1727000035`, game 2 starts at `1727000040`).

---

## 7. Synchronous Broadcast Mechanism

All server→client traffic goes through two helpers, which are only ever called with `room.lock` held:

```python
    def _send(self, player, frame: bytes):               # caller holds self.lock
        try:
            player.sock.sendall(frame)                   # whole frame or exception (B§2.3)
        except OSError:                                  # RST, EPIPE, ETIMEDOUT (F§5.3)
            self.pending_departures.append(player.sock)  # handled after this broadcast

    def _broadcast(self, msg: dict):                     # caller holds self.lock
        frame = encode_frame(msg)                        # serialize ONCE (B§2.6)
        for role in ("PLAYER_1", "PLAYER_2"):            # fixed order
            player = self.players[role]
            if player is not None and player.sock is not None:   # skip a held seat (Sprint 5)
                self._send(player, frame)                # same bytes to every client
```

**Guarantees:**

| Guarantee | How it is achieved |
|---|---|
| **Same content.** Both clients receive the same state. | One `encode_frame()` per broadcast, and the same `bytes` object is sent to each socket (R7) |
| **Atomic with the state change.** No client can see a state another client never sees, or a half-applied move. | The mutation and the broadcast to every client happen in one critical section |
| **Same order on every socket.** If update *A* is broadcast before *B*, both clients receive *A* first. | All sends are made under the lock (R3), and TCP preserves order within each connection |
| **No interleaved frames.** | Only one thread at a time can call `sendall()` on any client socket |
| **One dead client cannot stop delivery to the other.** | `_send()` catches `OSError`, the loop continues to the next player, and the dead player's departure runs afterwards in the same critical section. In a running game that departure pauses the game for a reconnect (T22). |

**Why not send after releasing the lock?** If threads took a snapshot, released the lock, and then sent, two broadcasts could cross: thread 1 snapshots state *s1*, thread 2 snapshots *s2* and sends it first, and a client would receive *s2* and then the stale *s1*. Holding the lock across the sends rules this out.

**What "synchronous" means here:** both clients get the update as part of the same atomic step, before any other event is processed. They are not literally delivered at the same microsecond. The gap between the two `sendall()` calls is the time to copy about 250 bytes into a kernel buffer (microseconds). Network latency to each CML subnet then dominates.

**Accepted risk:** `sendall()` blocks only if a client's TCP receive window **and** the server's send buffer (tens of KB or more) are full, i.e. a client that has stopped reading for hundreds of messages. A game produces at most about 30 frames per round, so this cannot happen in normal play. A client that stops reading also stops moving and is removed by the turn timer.

---

## 8. Stateful Disconnect & Reconnect (Sprint 5)

### 8.1 What Changes in the Thread Model

Nothing structural: the main thread still only accepts, each connection still gets its own session thread, and one lock still guards the whole room. Sprint 5 adds:

| Addition | Where | Notes |
|---|---|---|
| `Player.status` and a held seat | Shared resource 3 (§4.1) | A `TEMPORARILY_DISCONNECTED` player keeps their seat in `players` with `sock = None`, and is removed from `by_sock`. Broadcasts skip the seat (§7). |
| `reconnect_timer` | Shared resource 5, timer thread | `RECONNECT_GRACE_S` = 60 s. Started on the pause (T22), canceled on the resume (T23), the abandon (T25), or shutdown (T21). |
| CS8 `on_reconnect_timeout(gen)` | Timer thread | The grace period ran out: the dropped player forfeits (T24). |
| Pause (T22) | Inside CS2 (the dropped connection's `finally:`), or CS1/CS2/CS3/CS4/CS6 when a failed send is drained | The old session thread reports the drop and exits as before; the game outlives it. |
| Resume (T23) | Inside CS1 of the **new** connection's session thread | The returning client is accepted like any client: new socket, new session thread. Its `CONNECT` re-attaches that socket to the held seat. |

The client side mirrors this:
- `quit` sends `DISCONNECT`, a deliberate forfeit.
- Ctrl-C closes the socket with `SO_LINGER` 0. The client's kernel sends a TCP RST, so the server's blocked `recv()` raises `ConnectionResetError` at once, the same as a crash.

### 8.2 Why the Single Lock Keeps Pause and Resume Atomic

- **The pause is one critical section.** Forgetting the socket, stopping the turn timer, logging the held state, sending the paused `STATE_UPDATE` to the opponent, and starting the reconnect timer all happen while holding `room.lock`. No other thread can see a game that is half paused. A `MOVE` the opponent sends right after the pause is checked against `WAITING_FOR_RECONNECT` and rejected (`UNEXPECTED_MESSAGE`), so the held board cannot change.
- **The resume is one critical section.** Attaching the new socket, canceling the reconnect timer, and sending `STATE_RESUME` to the returning player and then to the opponent happen together, with a fresh turn timer. Both clients therefore receive the same snapshot, in the same order, before any `MOVE` can be processed (R3, R7).
- **No state is copied or rebuilt.** The board, turn, move count, and scores never leave the `Room` object. The pause changes only the player's socket and status, and the resume reads the same fields, so nothing can be lost between the two.
- **Races resolve by order, not by luck.** A reconnect racing the grace timer is decided by which critical section runs first, and the generation number (R5) makes the loser harmless (§4.6). A reconnect that arrives before the old connection's failure is noticed is handled in the same critical section that registers it: with the player's session token the stale socket is replaced (F§2.2), otherwise `ROOM_FULL`. The token check happens inside the same critical section, so a hijack attempt can never slip in between the check and the re-attach.

### 8.3 Disconnect & Reconnect Sequence Diagram

Alice's client is killed with Ctrl-C in the middle of game 2. She runs it again with the same name, and the game resumes. This mirrors the Sprint 5 reconnection architecture flow.

```mermaid
sequenceDiagram
    autonumber
    actor C1 as Client 1 (Alice, Player X)
    participant TA as Old session thread A
    participant R as Game Server Room (room.lock)
    participant TN as New session thread A2
    actor C2 as Client 2 (Bob, Player O)

    Note over C1,C2: Game 2 in progress, turn Alice, scores Alice 1 - Bob 0
    C1-xTA: Ctrl-C closes the socket with SO_LINGER 0 (TCP RST)
    Note over TA: recv() raises ConnectionResetError
    TA->>R: client_disconnected(Alice) acquires room.lock
    Note over R: T22 PLAYER_TURN to WAITING_FOR_RECONNECT
    Note over R: Alice TEMPORARILY_DISCONNECTED, board, turn and scores kept in memory, 60 s reconnect timer started
    R-->>C2: STATE_UPDATE (Alice disconnected. Waiting for reconnect...)
    Note over R: release room.lock
    TA->>TA: sock.close() outside the lock, thread exits
    C2->>R: MOVE while paused
    R-->>C2: ERROR UNEXPECTED_MESSAGE (game paused)
    Note over C1: Alice re-runs client.py with the same alias
    C1->>TN: new TCP connection, accept loop spawns session thread A2
    C1->>TN: CONNECT (player_id Alice)
    TN->>R: dispatch() acquires room.lock
    Note over R: alias matches the held seat, T23 to PLAYER_TURN
    Note over R: attach new socket, cancel reconnect timer, start a fresh turn timer
    R-->>C1: STATE_RESUME (board, scores Alice 1 - Bob 0, turn Alice)
    R-->>C2: STATE_RESUME (board, scores Alice 1 - Bob 0, turn Alice)
    Note over R: release room.lock
    Note over C1,C2: Game resumes without state loss
    opt Alice does not come back within 60 s
        R->>R: reconnect timer, CS8 on_reconnect_timeout
        Note over R: T24, Bob wins by forfeit (CONNECTION_LOST), then LOBBY_WAIT
    end
```

The server log for this sequence shows each step:
1. `Connection to Alice lost abruptly: ConnectionResetError(...)`
2. `FSM T22 PLAYER_TURN -> WAITING_FOR_RECONNECT`
3. `Game state kept in memory: ...`
4. `Re-attached Alice to the new connection from ... after n s away`
5. `FSM T23 WAITING_FOR_RECONNECT -> PLAYER_TURN`
6. `Restored game 2: ...`
7. the two `STATE_RESUME` sends

---

## 9. Revision History

| Version | Date | Changes |
|---|---|---|
| 1.0 | 2026-10-18 | Initial Sprint 2 design: thread-per-client model with one `threading.Lock`, connection lifecycle, capacity plan, shared-resource and critical-section analysis, locking rules, race-condition table, four Mermaid sequence diagrams (lifecycle, race, move round-trip, score broadcast), score storage and broadcast design, synchronous broadcast guarantees. |
| 1.1 | 2026-12-06 | Sprint 5 stateful disconnect & reconnect:<br>• Reconnect timer thread and critical section CS8 (§2.4, §3.1, §4.3).<br>• Held seats (`Player.status`, `sock = None`) and `reconnect_timer` (§4.1).<br>• Pause and resume in the lifecycle (§3.2), with new races (§4.6).<br>• Score lifetime across a reconnect (§6).<br>• Broadcast skips a held seat (§7).<br>• New §8 with a reconnect sequence diagram.<br>• File renamed from `docs/concurrency_design.md` to `sprint_2_concurrency.md`; Revision History moved from §8 to §9. |
