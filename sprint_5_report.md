# Sprint 5: Impairment, Reconnection & Architectural Report

Evan Lira · CS 457 · Sprint 5

Video walkthrough: [`sprint_5_video_walkthrough.mp4`](sprint_5_video_walkthrough.mp4) · Degraded-network capture: [`sprint_5_degraded_network.pcap`](sprint_5_degraded_network.pcap)

---

## Part A: Impairment & Stateful Reconnection Testing

### 1. CML Link Condition Parameters

Link **EL-R1 Gi0/3 ↔ EL-Server eth0** (Subnet C). Every client–server game message crosses this link.

![CML link condition on the EL-R1 Gi0/3 to EL-Server link: latency, jitter, and packet loss](docs/images/sprint5/fig01_link_condition.png)

### 2. Wireshark Link Degradation Analysis

`sprint_5_degraded_network.pcap` was captured on the same link during four games, including the reconnect test: 493 packets, 18 TCP retransmissions, 6 duplicate ACKs, and 86 of the 89 measured ACK round-trip times above 90 ms (median 110 ms).

#### TCP Retransmissions and Retransmission Timeouts (`tcp.analysis.retransmission`)

![Wireshark filtered on tcp.analysis.retransmission: 18 retransmitted segments; frame 21 was resent after a 660 ms retransmission timeout](docs/images/sprint5/fig02_retransmissions.png)

#### TCP Duplicate ACKs (`tcp.analysis.duplicate_ack`)

![Wireshark filtered on tcp.analysis.duplicate_ack: 6 duplicate ACKs; frame 53 duplicates the ACK in frame 43](docs/images/sprint5/fig03_dup_acks.png)

#### RTT Delays (`tcp.analysis.ack_rtt > 0.09`)

![Wireshark filtered on tcp.analysis.ack_rtt > 0.09: frame 18 acknowledges frame 17 after 120 ms; initial RTT 199 ms](docs/images/sprint5/fig04_rtt_delay.png)

### 3. Stateful Reconnection Console Logs

Client 1 (Alice) was terminated with Ctrl-C during game 4 (Bob to move, score 2–1). The client aborts the TCP connection with a reset, like a crash. Client 1 was then started again with the same name and presented the session token saved by its first run, so the server re-attached it to the held seat with the board, scores, and turn unchanged. An impostor run in between used the name `ALice`; names are case-sensitive, so it was refused with `ROOM_FULL`. An impostor using the exact name without the token is refused with `RECONNECT_DENIED` (last figure).

#### Server: abrupt disconnect, state held in memory, re-attach

![EL-Server log: ConnectionResetError, T22 to WAITING_FOR_RECONNECT, game state kept in memory, re-attach, T23, STATE_RESUME](docs/images/sprint5/fig05_server_reconnect_log.png)

#### Client 2: game paused, then resumed

![EL-Client2: paused message, then GAME RESUMED with the same board and scores](docs/images/sprint5/fig06_client2_paused_resumed.png)

#### Client 1: Ctrl-C, rejoin with the same name, STATE_RESUME

![EL-Client1: Ctrl-C, rerun, reconnected, GAME RESUMED](docs/images/sprint5/fig07_client1_ctrl_c_rejoin.png)

#### Hijack attempt: same name, wrong session token

![A client using Alice's name without her session token is refused with RECONNECT_DENIED](docs/images/sprint5/fig08_hijack_denied.png)

---

## Part B: Architectural Choices & Project Retrospective

### 1. Architectural Model Selection (Threads vs. Selectors)

**Choice: multi-threading.**
- **Threads.** The main thread runs the `accept()` loop and starts one daemon `threading.Thread` per client socket. Each session thread runs a plain blocking `recv()` loop for its socket. Three kinds of `threading.Timer` threads handle the turn timeout, the delay before the next game, and the 60 s reconnect grace period.
- **Shared state.** The board, the turn, the players, the scores, and the timers live in one `Room` object, guarded by **one `threading.Lock`**.
- **One event, one critical section.** Every event is handled inside that lock from start to finish: a received frame, a dropped connection, or a timer firing. This includes validating a move, updating the board, and broadcasting the result.

**Why threads fit this project:**
- **Simple, linear code.** Each client's session is one loop: receive bytes, split frames, dispatch. There are no per-socket write buffers and no partial-send bookkeeping. This kept the code close to the FSM in `sprint_1_fsm.md`, where every transition T1–T25 is a few lines of `Room`.
- **The load is tiny.** One room holds two players, plus at most `MAX_SESSIONS` = 8 sockets. Messages are under 600 bytes, and a client sends one every few seconds. So the cost of a thread per socket is irrelevant, and Python's GIL does not matter: the threads spend almost all their time blocked in `recv()`.
- **Correctness is easy to argue.** With one lock and no I/O outside the critical section except `recv()`, two events can never interleave. Moves from both players arriving at the same instant are serialized (the concurrency flood test checks this). Reconnection is also atomic: the pause (T22) and the resume (T23) each happen in one critical section, so a move can never land between "seat freed" and "seat re-attached".
- **Timers are built in.** `threading.Timer` gives a cancellable callback. Each timer carries the room's `timer_gen` counter, so a timer that fires after being replaced is ignored.

**Trade-offs compared with `select`/`selectors`:**

| Factor | Threads (chosen) | `selectors` event loop |
|---|---|---|
| Resource overhead | One OS thread and stack per connection. Negligible at ≤ 8 sockets, but grows linearly. | One thread for all sockets. Memory per connection is only its buffers. |
| Context switching | The OS switches threads whenever a `recv()` returns. Cheap at this scale, wasteful at thousands of connections. | No thread switches; the loop dispatches ready sockets itself. |
| Synchronization primitives | Needs a mutex (`threading.Lock`) around all shared state, plus rules to stay deadlock-free: no blocking `join()` while holding the lock, private helpers never re-enter public methods, stale timers neutralized by a generation counter. No queues are needed because each event is handled directly under the lock. | No locks: only one thread touches the state. Instead it needs per-connection output queues, non-blocking `send()` with partial-write handling, and its own timer heap for timeouts. |
| State isolation | Per-connection state (socket, `FrameReader` buffer) is naturally private to its session thread. Shared game state is centralized in `Room`. | Per-connection state must be stored in the selector's `data` field and looked up on every event. |
| Failure isolation | An exception in one session is caught in that thread. The others keep running, and the room is cleaned up in `finally`. | One unhandled exception in a callback can stop the whole loop unless every callback is wrapped. |
| Scalability | Fine for tens of connections. Poor for thousands (thread memory and scheduling). | Scales to thousands of connections in one process. The better choice for a server hosting many rooms. |

**Conclusion.** For a two-player game the threaded design is simpler to write, read, and verify, and its costs never show up. A version with many concurrent rooms would move to `selectors` (or `asyncio`) and keep the same `Room` logic.

### 2. Library Choices & Rationale

Only the Python standard library is used, so the CML Alpine nodes need nothing beyond `python3`.

| Library | Used in | Why it was chosen, and how it supports the protocol |
|---|---|---|
| `socket` | `server.py`, `client.py`, `framing.py` | TCP sockets (`AF_INET`, `SOCK_STREAM`), `bind`/`listen`/`accept`/`connect`, `sendall`/`recv`. DNS resolution of `server.lira.edu` through `gethostbyname` (the CML router answers it), with `socket.gaierror` handled cleanly. Socket options: `SO_REUSEADDR` for quick server restarts, `TCP_NODELAY` so small game messages are sent immediately, `SO_KEEPALIVE` with a short idle time so a dead client is noticed within seconds, and `SO_LINGER` 0 so Ctrl-C aborts the connection with a reset. `shutdown()` sends FIN after a final error message. |
| `threading` | `server.py`, `client.py` | `Thread` (one session per client; the client's keyboard-input thread), `Lock` (the room lock; the client's print and send locks), `Timer` (turn timeout, next-game delay, reconnect grace), `Event` (the client's "quitting" flag). |
| `json` | `framing.py`, `protocol.py`, `client.py` | Serializes every message to compact JSON (`separators=(",", ":")`), which guarantees the only `\n` byte is the frame delimiter, and parses incoming frames. The client also uses it for its small session-token file. |
| `secrets` | `client.py` | Generates the 128-bit random session token (`token_hex(16)`) that authenticates a reconnect. `random` is not suitable for secrets. |
| `hmac` | `server.py` | `hmac.compare_digest()` compares session tokens in constant time, so the comparison time leaks nothing about the token. |
| `argparse` | `cli.py`, `server.py`, `client.py` | The required command-line flags (`-p`, `-i`, `-v`, `-h`) with usage text and range-checked port numbers. |
| `logging` | `server.py` | Timestamped server log with the thread name on every line, which shows which session thread handled which event. FSM transitions are logged as `FSM T22 ...` for tracing. |
| `sys` | `server.py`, `client.py` | Exit codes (1 on DNS or connect failure) and stdout for logging. |
| `signal` | `server.py` | `SIGTERM` shuts the server down the same way as Ctrl-C: `SERVER_SHUTDOWN` goes to every client. |
| `enum` | `server.py` | The FSM states as an `Enum`, so a typo in a state name is an error instead of a silent new state. |
| `dataclasses` | `server.py` | The `Player` record (alias, role, socket, connection status, drop time). |
| `random` | `server.py` | Picks who moves first in game 1 (SOW §1.2). |
| `time` | `server.py`, `protocol.py` | `time.time()` for message timestamps, and `time.monotonic()` for how long a dropped player was away. |
| `re` | `protocol.py`, `client.py` | Validates aliases against `^[A-Za-z0-9_-]{1,16}$` with `fullmatch()`, and parses typed moves such as `1 2`. |
| `struct` | `client.py` | Packs the `linger` structure for `SO_LINGER`. |
| `os` | `client.py` | Creates the session-token file with permissions `0600` (`os.open`), finds the home directory, and calls `os._exit()` so the client ends promptly even while its input thread is blocked in `input()`. |
| `unittest` (+ `subprocess`, `io`, `contextlib`, `pathlib`) | `tests/` | Automated tests: blueprint conformance (expected bytes are read from `sprint_1_protocol.md` itself), the server over real sockets including the reconnect scenarios, and both programs run as real processes. |
| `selectors` | not used | Considered and rejected in favor of threads (see §1). |

### 3. Project Retrospective

**What went right**
- **Designing before coding.** The protocol blueprint and the FSM (Sprint 1) and the concurrency design (Sprint 2) came first. The code then mapped one-to-one onto the transitions, and the server logs each one (`FSM T9 ... turn passes to Bob`), which made debugging and the demo easy to follow.
- **A readable protocol.** Newline-delimited JSON is easy to inspect: Wireshark's *Follow TCP Stream* shows whole messages. `FrameReader` handles TCP coalescing and fragmentation in one place.
- **Tests that read the spec.** The conformance tests take their expected bytes from the blueprint document, so the code and the spec cannot drift apart without a test failing. The new reconnect examples in the blueprint are checked byte for byte the same way.
- **One lock, no race bugs.** Handling every event as one critical section kept concurrency simple. No race showed up in testing, including a test where both players flood the server with moves at the same time.
- **The network.** On the CML network (Sprint 4), DHCP, DNS, routing, and NAT worked as designed, and the client finds the server by name. Because TCP retransmits lost segments, the game itself needs no loss handling on the impaired link (Part A).
- **Reconnection fit cleanly.** Stateful reconnection was one new FSM state with four transitions, plus small changes to how the engine finds the connected players. Reconnects are authenticated with a per-player session token, so another client cannot take a dropped player's seat.

**What went wrong (challenges)**
- **The first CML export missed the router configuration.** The Sprint 4 export had `configuration: []` because the router config was never extracted (NODES → EXTRACT CONFIGS) before downloading. The export had to be redone.
- **Alpine nodes needed manual fixes.** Pasting several `sudo` lines at once lost lines to the password prompt. CML did not replace the `inserthostname-here` placeholder, and the runtime IP settings disappear when a node restarts, so they must be re-applied.
- **Ctrl-C changed meaning.** In Sprint 3, Ctrl-C sent a graceful `DISCONNECT`, which forfeits the game. Sprint 5 needed Ctrl-C to behave like a crash so the game would be held. The client now aborts the connection with a reset, and `quit` remains the graceful exit.
- **Resets can be lost.** On the 10 % loss link, a reset is sent only once and can be dropped, so the server may not notice a crashed client right away. Two fixes:
  - The server's TCP keepalive probes a silent client after 5 s, and the dead client's host answers with a reset.
  - A reconnect carrying the player's session token is accepted even before the old connection's failure is noticed.
- **The plan changed.** The original SOW planned two routers; Sprint 4 switched to one router, and the SOW was updated to match.

**Lessons learned and future improvements**
- **Plan for failure early.** Writing the disconnect behavior into the FSM from Sprint 1 made the Sprint 5 changes small.
- **Reconnection is a security feature too.** The first reconnect design identified a returning player by alias only, which would let anyone who knows a dropped player's name take the seat. Binding each seat to a random session token that the client keeps locally, and checking it in constant time, closed that hole without changing any server-to-client message.
- **Encrypt the traffic.** The session token travels in cleartext like every other frame. It stops another player from taking a seat, but not someone who can capture the traffic, as the Part A capture does. TLS (Python's `ssl` module) would fix that.
- **Detect hung clients.** TCP keepalive now detects a dead client or host within seconds. A client process that hangs while its host keeps answering keepalives would still only be caught by the 60 s turn timer; application-level heartbeats would catch that too.
- **Scale and persistence.** Several rooms would justify a `selectors` or `asyncio` design. Persisting the room to disk would let a game survive a server restart, not only a client drop.
- **Smoother client.** The client could reconnect automatically instead of the player re-running it.
