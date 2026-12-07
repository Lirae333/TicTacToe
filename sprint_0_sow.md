# CS 457 Project Statement of Work (SOW) & Protocol Specification Template

**Student Name:** Evan Lira
**Date:** 2026-09-20 (Sprint 0); placeholders filled in with the final design on 2026-12-06 (Sprint 5)
**Course:** CS 457 - Computer Networks  
**Target Server Domain:** `server.lira.edu`  

---

## 1. Game Selection & Scope (Sprint 0)

> Planning is going to be an iterative process through the sprints so you don't have to have all the details now. Focus on big overview concepts. You will be updating the SOW as we plan.
> You have a lot of freedom to choose a game. There are a couple caveats.  

> - It must run in the console. The lab nodes won't be able to handle extensive graphics.
> - It has to be self-contained. You can use a internet-connector to download you code, but because the architecture must run 5 nodes you won't be able to run 
> - You are encouraged to use python, but I'm not going to make it a strict requirement. The instructor and TA's ability to help with C or Rust, etc will be diminished in other languages.

### 1.1 Game Overview
- **Chosen Game:** Tic-Tac-Toe
- **Player Capacity:** 2 Players (Simulated via 2 CML Client nodes)
- **Game Summary:** turn-based game played on a 3x3 grid by two players using symbols X and O, where the objective is to get three of your symbol in a row, col, or diagonal.

### 1.2 Core Game Rules & Win/Draw Conditions
- **Turn Mechanics:** Randomly decided for first game, following games are alternated 
- **Victory Condition:** Get three of there chosen icon(X or O) in a row
- **Draw/Tie Condition:** If neither player gets 3 in a row and all spaces are filled, a draw is given and game is reset or quit

**Github:** https://github.com/Lirae333/TicTacToe

---

## 2. Application-Layer Messaging Protocol Blueprint (Sprint 1 Deliverable)

Full specification: [`sprint_1_protocol.md`](sprint_1_protocol.md).

### 2.1 Message Transport & Serialization Format
- **Transport Protocol:** TCP (one long-lived connection per client, port 5457)
- **Serialization Format:** JSON (UTF-8)
- **Framing Mechanism:** Newline-delimited (`\n`) JSON payloads, at most 4096 bytes per frame

### 2.2 Message Schema Definitions

#### Message Types:
1. `CONNECT` (Client -> Server): Request to join the game room.
2. `LOBBY_WAIT` (Server -> Client): Notification that server is waiting for Player 2.
3. `GAME_START` (Server -> Clients): Game initiated, assigns roles (e.g. Player X vs Player O).
4. `MOVE` (Client -> Server): Player action (e.g., cell coordinates or answer choice).
5. `STATE_UPDATE` (Server -> Clients): Broadcast current game board / state and active player turn.
6. `GAME_OVER` (Server -> Clients): Victory / Draw notification with final scores.
7. `ERROR` (Server -> Client): Invalid move or malformed packet error.
8. `DISCONNECT` (Client -> Server): Intentional quit (added in Sprint 1).
9. `STATE_RESUME` (Server -> Clients): A dropped player reconnected; the held game continues (added in Sprint 5).

#### Example JSON Protocol Schema:
```json
{
  "msg_type": "MOVE",
  "player_id": "Alice",
  "payload": {
    "row": 0,
    "col": 2
  },
  "timestamp": 1727000005
}
```

---

### 2.3 Game State Machine (FSM) Design (Sprint 1 Deliverable)
- **State Transitions:** `INIT` -> `WAITING_FOR_PLAYERS` -> `GAME_START` -> `PLAYER_TURN` -> `EVALUATE_MOVE` -> `CHECK_WIN_DRAW` -> `GAME_OVER` -> `CLEANUP`, plus `WAITING_FOR_RECONNECT` for a dropped player (Sprint 5). Full specification with transitions T1–T25: [`sprint_1_fsm.md`](sprint_1_fsm.md).

---

## 3. Game Behavior & Server Concurrency Architecture (Sprint 2 Deliverable)

Full specification: [`sprint_2_concurrency.md`](sprint_2_concurrency.md).

### 3.1 Server Concurrency Strategy
- **Architecture Choice:** Multi-Threading (`threading.Thread`): one session thread per client socket, plus `threading.Timer` threads for the turn timeout, the next-game delay, and the reconnect grace period.
- **Synchronization Logic:** All shared game state (board, turn, players, scores, timers) lives in one `Room` object guarded by a single `threading.Lock`. Every event (a received frame, a disconnect, a timer firing) runs as one critical section, so turn processing can never interleave.

### 3.2 State & Score Synchronization Across Clients
- **Turn Enforcement:** Inside the critical section the server checks that the sender's registered alias is `current_turn` before it touches the board, and rejects anything else with `NOT_YOUR_TURN`.
- **Score & Board Synchronization:** After every accepted move the server broadcasts one `STATE_UPDATE` (identical bytes to both players) with the full board, the active turn, and the scores. Clients redraw from that message only.

---

## 4. Coding & AI Implementation Plan (Sprint 3)

- **Permitted AI Tools:** Claude, ChatGPT, GitHub Copilot.
- **AI Prompting & Constraint Strategy:** A system prompt containing a schema card of every message, plus task prompts with fixed function signatures, so generated code matches the protocol blueprint and FSM exactly. Every AI output is checked with a review checklist and with tests built from the blueprint's own wire examples. See [`docs/ai_prompts.md`](docs/ai_prompts.md).
- **Implementation Risk Management:** The protocol and FSM were designed before any code. Code was written module by module (framing, protocol, game rules, server, client), with automated tests for each before moving on.

---

## 5. CML Multi-Subnet Topology & Wireshark Deployment Plan (Sprint 4 & 5 Deliverable)

> For now you can use the topology below. We may update this when we get to defining subnets.

The final design uses **one router** (R1) instead of the two-router plan above, as Sprint 4 specified. The topology export is [`sprint_4_topology.yaml`](sprint_4_topology.yaml).

### 5.1 Subnet & Router Design
- **Subnet A (Client 1):** `192.168.10.0/24` (Interface `Gi0/1` on Router R1)
- **Subnet B (Client 2):** `192.168.11.0/24` (Interface `Gi0/2` on Router R1)
- **Subnet C (Game Server):** `192.168.20.0/24` (Interface `Gi0/3` on Router R1)
- **External connector (NAT):** Interface `Gi0/0` on Router R1, address by DHCP, NAT overload for all three subnets

### 5.2 DHCP Pools & DNS Configuration Plan
- **Router R1 DHCP Pool 1 (`CLIENT1_POOL`):** `192.168.10.0/24` (`.1` excluded), gateway `192.168.10.1`, DNS `192.168.10.1`.
- **Router R1 DHCP Pool 2 (`CLIENT2_POOL`):** `192.168.11.0/24` (`.1` excluded), gateway `192.168.11.1`, DNS `192.168.11.1`.
- **Router R1 DNS:** Configured with `ip dns server` and static host mapping `server.lira.edu` -> `192.168.20.100`.

### 5.3 Deployment Strategy & Wireshark Trace Capture
- **CML Deployment Strategy:** Deploy `server.py` onto the Subnet C node `EL-Server` (`192.168.20.100`), and `client.py` onto `EL-Client1` (Subnet A) and `EL-Client2` (Subnet B), all behind Router `EL-R1`.
- **Cisco Infrastructure Configuration:** Router R1 DHCP pools (`CLIENT1_POOL`, `CLIENT2_POOL`) and DNS (`ip host server.lira.edu 192.168.20.100`).
- **Wireshark Trace Capture Plan:** DNS query/response resolution (`sprint_4_dns_lookup.pcap`, Sprint 4) and gameplay under CML link impairment (`sprint_5_degraded_network.pcap`, Sprint 5).
