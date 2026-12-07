# Networked Tic-Tac-Toe (CS 457)

A two-player, console-based Tic-Tac-Toe game played over TCP. One server hosts the game room, and two clients connect to it by DNS name. The protocol is the project's own: newline-delimited JSON. The server is the authority for the board, the turns, and the scores. It runs one thread per client, and it keeps a game alive when a player's connection drops, so the player can reconnect and continue (Sprint 5).

The final deployment runs in Cisco Modeling Labs: one router (`EL-R1`) connects three subnets, and it gives the clients their addresses by DHCP and resolves `server.lira.edu` by DNS.

## Requirements

- Python 3.8 or newer (tested with 3.12). Only the standard library is used, so there is nothing to install.
- macOS or Linux (the CML nodes run Alpine Linux: `sudo apk add python3 git`).

## Running the Game

Start the server. It listens on all interfaces (`0.0.0.0`):

```bash
python3 server.py -p 5457
```

Then start one client in each of two other terminals:

```bash
python3 client.py -i localhost -p 5457
```

On the CML network, use the server's DNS name instead: `python3 client.py -i server.lira.edu -p 5457`.

Each player enters a name (1–16 letters, digits, `_` or `-`). The first player to join is Player 1 (X) and waits in the lobby, and the game starts when Player 2 (O) joins. Who moves first in game 1 is random, and the next game starts automatically 5 s after a win or draw, with the other player moving first. The scores carry over from game to game.

### Command-line flags

| Program | Flag | Meaning |
|---|---|---|
| `server.py` | `-p PORT`, `--port PORT` | TCP port to listen on (1024–65535). Required. |
| `server.py` | `-v`, `--verbose` | Also log every raw JSON frame sent and received |
| `server.py` | `-h`, `--help` | Show usage |
| `client.py` | `-i SERVER_HOSTNAME_OR_IP` | Server DNS name (resolved through DNS) or IPv4 address. Required. |
| `client.py` | `-p PORT`, `--port PORT` | Server TCP port (1024–65535). Required. |
| `client.py` | `-h`, `--help` | Show usage |

An unknown host name, a refused connection, or a bad port prints a clear message and exits with status 1.

### In-game commands

| Command | Effect |
|---|---|
| `row col` (e.g. `1 2`) | Place your symbol at row 1, column 2 (rows and columns are 0–2) |
| `board` | Show the board again |
| `help` | List the commands |
| `quit` | Leave on purpose. Your opponent wins if a game is running. |
| Ctrl-C | Drop the connection abruptly. The server holds your game for 60 s, and running the client again with the **same name** rejoins it where it stopped. |

### Disconnect and reconnect

If a player's connection drops in the middle of a game (crash, Ctrl-C, closed terminal, or network failure), the server does not end the game:

1. The server marks the player `TEMPORARILY_DISCONNECTED` and keeps the board, scores, and turn in memory.
2. It tells the opponent the game is paused.
3. It waits up to 60 s. When the same name connects again, both players receive `STATE_RESUME` and play continues with nothing lost.
4. If nobody comes back in time, the dropped player forfeits.

**Hijack protection.** Reconnects are authenticated:
- The first time a name is used with a server, the client creates a random secret session token and saves it in `~/.tictactoe_session.json` (permissions 0600). Set `TICTACTOE_SESSION_FILE` to use another file.
- Every `CONNECT` carries that token, and the server gives a held seat back only to a client presenting the same one.
- Anyone else trying the name gets `RECONNECT_DENIED`.

The server also uses TCP keepalive, so a crashed client is noticed within seconds.

The details are in [`sprint_1_protocol.md` §7.7](sprint_1_protocol.md#77-stateful-reconnection-sprint-5).

### Tests

```bash
python3 -m unittest -v
```

The tests cover:
- protocol conformance against the blueprint's own wire examples;
- the server over real TCP sockets, including the reconnect scenarios;
- the client display;
- both programs run as real processes.

## Repository Layout

| Path | Contents |
|---|---|
| [`server.py`](server.py) | Server: CLI, accept loop, one session thread per client, and the `Room` (all game state and the FSM, transitions T1–T25, behind one `threading.Lock`), including the reconnect grace period |
| [`client.py`](client.py) | Client: CLI, DNS lookup with graceful `socket.gaierror` handling, registration, board and score display, player input, and reconnect handling |
| [`protocol.py`](protocol.py) | Protocol constants, one builder per message type, and message validation with the blueprint's error codes |
| [`framing.py`](framing.py) | Newline-delimited framing: `encode_frame()` and `FrameReader` (coalescing and fragmentation) |
| [`game.py`](game.py) | Tic-Tac-Toe rules: empty board, bounds check, win detection |
| [`cli.py`](cli.py) | Shared command-line helpers: port range check and usage errors |
| [`tests/`](tests/) | Automated tests (`unittest`) |
| [`sprint_0_sow.md`](sprint_0_sow.md) | Statement of Work |
| [`sprint_1_protocol.md`](sprint_1_protocol.md) | Application protocol blueprint |
| [`sprint_1_fsm.md`](sprint_1_fsm.md) | Server finite state machine |
| [`sprint_2_concurrency.md`](sprint_2_concurrency.md) | Concurrency architecture and sequence diagrams |
| [`docs/`](docs/) | AI prompting strategy, the Sprint 3 execution log, and report images |
| `sprint_4_*` | CML topology export, DNS capture, and network verification report |
| `sprint_5_*` | Impairment and architecture report, degraded-network capture, and video walkthrough |

## Deliverables by Sprint

| Sprint | Deliverable | File |
|---|---|---|
| 0 | Statement of Work | [`sprint_0_sow.md`](sprint_0_sow.md) |
| 1 | Application Protocol Blueprint (message schemas, `\n` framing, wire examples, disconnect handling) | [`sprint_1_protocol.md`](sprint_1_protocol.md) |
| 1 | Game State Machine Specification (Mermaid `stateDiagram-v2`, transitions, connection termination) | [`sprint_1_fsm.md`](sprint_1_fsm.md) |
| 1 | AI Prompting & Constraint Strategy | [`docs/ai_prompts.md`](docs/ai_prompts.md) |
| 2 | Concurrency Architecture and State & Score Broadcast Sequence Diagrams | [`sprint_2_concurrency.md`](sprint_2_concurrency.md) |
| 3 | Source code | [`server.py`](server.py), [`client.py`](client.py), and the helper modules above |
| 3 | Gameplay execution log | [`docs/sprint3_execution_log.md`](docs/sprint3_execution_log.md) |
| 4 | CML topology export | [`sprint_4_topology.yaml`](sprint_4_topology.yaml) |
| 4 | Wireshark DNS capture | [`sprint_4_dns_lookup.pcap`](sprint_4_dns_lookup.pcap) |
| 4 | Network verification report | [`sprint_4_network_report.md`](sprint_4_network_report.md) |
| 5 | Combined impairment, reconnection & architectural report | [`sprint_5_report.md`](sprint_5_report.md) |
| 5 | Wireshark capture under CML link impairment | [`sprint_5_degraded_network.pcap`](sprint_5_degraded_network.pcap) |
| 5 | Video walkthrough | [`sprint_5_video_walkthrough.mp4`](sprint_5_video_walkthrough.mp4) |
