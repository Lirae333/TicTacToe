# Networked Tic-Tac-Toe (CS 457)

A two-player, console-based Tic-Tac-Toe game played over TCP. One server hosts the game room and two clients connect to it.

## Sprint 1: Protocol & FSM Design

| Deliverable | File |
|---|---|
| Application Protocol Blueprint (message schemas, `\n` framing, wire examples, disconnect/forfeit handling) | [`docs/protocol_blueprint.md`](docs/protocol_blueprint.md) |
| Game State Machine Specification (Mermaid `stateDiagram-v2`, transitions, connection termination) | [`docs/fsm_specification.md`](docs/fsm_specification.md) |
| AI Prompting & Constraint Strategy | [`docs/ai_prompts.md`](docs/ai_prompts.md) |

## Sprint 2: Game Behavior & Server Concurrency Architecture

| Deliverable | File |
|---|---|
| Concurrency Architecture Document (thread-per-client model, connection lifecycle, `threading.Lock` strategy, score synchronization) | [`docs/concurrency_design.md`](docs/concurrency_design.md) |
| State & Score Broadcast Sequence Diagrams (Mermaid `sequenceDiagram`, embedded) | [`docs/concurrency_design.md` §5–§6](docs/concurrency_design.md#5-client-state--turn-synchronization) |

## Sprint 3: Socket Coding & Application Implementation

| Deliverable | File |
|---|---|
| Source code | [`server.py`](server.py), [`client.py`](client.py), and the modules below |
| Intermediate gameplay execution log (two clients, server, multi-turn game on localhost) | [`docs/sprint3_execution_log.md`](docs/sprint3_execution_log.md) |

### Running the game

Requires Python 3.8 or newer and only the standard library, so there is nothing to install.

Start the server. It listens on all interfaces (`0.0.0.0`):

```bash
python3 server.py -p 5457
```

Then start one client in each of two other terminals:

```bash
python3 client.py -i localhost -p 5457
```

On the CML network (Sprint 4), give the server's DNS name instead, for example `-i server.lira.edu`. Each player enters a name, then moves by typing `row col` (for example `1 2`; rows and columns are 0-2). `board` redraws the board, `help` lists the commands, and `quit` leaves the game. Run either program with `-h` for usage. `python3 server.py -p 5457 -v` also logs every raw JSON frame.

### Source files

| File | Responsibility |
|---|---|
| [`server.py`](server.py) | CLI (`-h`, `-p`), accept loop on `0.0.0.0`, one session thread per client, and the `Room`: all game state and the FSM (transitions T1-T21) behind one `threading.Lock` |
| [`client.py`](client.py) | CLI (`-h`, `-i`, `-p`), DNS lookup with graceful `socket.gaierror` handling, registration, board and score display, and player input |
| [`framing.py`](framing.py) | Newline-delimited JSON framing: `encode_frame()` and `FrameReader` (handles coalescing and fragmentation) |
| [`protocol.py`](protocol.py) | Protocol constants, one builder per message type, and message validation with the blueprint error codes |
| [`game.py`](game.py) | Tic-Tac-Toe rules: empty board, bounds check, win detection |
| [`cli.py`](cli.py) | Shared command-line helpers: port range check (1024-65535) and usage errors |
| [`tests/`](tests/) | Automated tests (`unittest`): protocol conformance against the blueprint, server integration over real TCP sockets, client display, and both programs run as real processes |

### Tests

```bash
python3 -m unittest -v
```

## Sprint 4: CML 1-Router Network Topology & Infrastructure Deployment

| Deliverable | File |
|---|---|
| CML topology export | [`sprint_4_topology.yaml`](sprint_4_topology.yaml) |
| Wireshark DNS capture | [`sprint_4_dns_lookup.pcap`](sprint_4_dns_lookup.pcap) |
| Network verification report | [`sprint_4_network_report.md`](sprint_4_network_report.md) |
