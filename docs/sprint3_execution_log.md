# Sprint 3: Intermediate Gameplay Execution Log

| | |
|---|---|
| **Project** | CS 457 Networked Tic-Tac-Toe |
| **Author** | Evan Lira |
| **Recorded** | 2026-11-15, 18:58:53 to 18:59:20 (local time) |
| **Machine** | macOS, Python 3.12.7 |
| **Network** | Local test: the server binds `0.0.0.0:5457` and both clients connect to `localhost` (127.0.0.1) |
| **Programs** | [`server.py`](../server.py) and [`client.py`](../client.py) from this repository, unmodified |

This log is the capture of one real session with three consoles: the server and two clients, connected at the same time. It shows game 1 played to a win (7 accepted moves and 2 rejected ones), the second game starting by itself, a player quitting in the middle of game 2, and the server being stopped with Ctrl-C. Sections 5 to 7 add the command-line checks, the raw wire format, and the automated test run.

**How it was recorded.** The three programs ran in three console sessions on one Mac. Each player's input was fed to that client's standard input by a small helper script instead of being typed by hand (the script is not part of the submission), and every console's output was captured exactly as printed. Text a player typed appears right after the prompt, where a terminal would echo it. The `^C` line in the server console marks the operator pressing Ctrl-C.

## Contents

1. [Session Timeline](#1-session-timeline)
2. [Server Console](#2-server-console)
3. [Client 1 Console (Alice)](#3-client-1-console-alice)
4. [Client 2 Console (Bob)](#4-client-2-console-bob)
5. [Command-Line Checks](#5-command-line-checks)
6. [Wire-Level View (server `-v`)](#6-wire-level-view-server--v)
7. [Code Style and Automated Tests](#7-code-style-and-automated-tests)
8. [What This Log Demonstrates](#8-what-this-log-demonstrates)

## 1. Session Timeline

Times come from the server console in section 2.

| Time | What happened | FSM transition |
|---|---|---|
| 18:58:53 | The server starts and listens on `0.0.0.0:5457` | T1 |
| 18:58:54 | Client 1 connects; the server starts session thread `session-127.0.0.1:62204` for it | |
| 18:58:55 | Client 1 registers as **Alice**, becomes Player 1 (X), and waits in the lobby | T2 |
| 18:58:56 | Client 2 connects; the server starts a second session thread, `session-127.0.0.1:62205` | |
| 18:58:57 | Client 2 registers as **Bob** and becomes Player 2 (O). Game 1 starts; Bob was picked at random to move first | T3, T5 |
| (client side) | Alice types a move during the other player's turn; Alice's client refuses it locally ("It's not your turn") | |
| 18:59:00 | Bob plays `3 3`; the server rejects it with `OUT_OF_BOUNDS`, and it stays Bob's turn | T6, T7 |
| 18:59:02 | Alice plays `1 1`, which is taken; the server rejects it with `CELL_OCCUPIED` | T6, T7 |
| 18:59:01 to 18:59:10 | 7 accepted moves. After each one, both clients receive the same `STATE_UPDATE` | T6, T8, T9 |
| 18:59:10 | Bob wins game 1. Final score Alice 0, Bob 1 is sent to both players | T10 |
| 18:59:15 | Game 2 starts automatically after the 5 s pause; Alice moves first this time (alternated) | T17, T5 |
| 18:59:18 | After one move in game 2, Bob types `quit`. Alice wins by forfeit and returns to the lobby | T12, T14, T18 |
| 18:59:20 | Ctrl-C on the server: Alice receives `SERVER_SHUTDOWN`, and the server stops cleanly | T21 |

In total, 8 moves were accepted across the two games (the requirement is at least 3 turns).

## 2. Server Console

Each line shows the time, the **thread** that did the work, and the event. `<-` is a message received, `->` is a message sent (`-> Alice, Bob` is one broadcast to both players), and `FSM Tn` is a state transition from the [FSM specification](fsm_specification.md#22-state-transition-table). Both session threads appear, along with the main thread and the next-game timer thread.

```
$ python3 server.py -p 5457
18:58:53 [MainThread] INFO Tic-Tac-Toe server listening on 0.0.0.0:5457 (TCP). Press Ctrl-C to stop.
18:58:53 [MainThread] INFO FSM T1  INIT -> WAITING_FOR_PLAYERS: server started and listening
18:58:54 [MainThread] INFO Accepted connection from 127.0.0.1:62204 (thread session-127.0.0.1:62204)
18:58:55 [session-127.0.0.1:62204] INFO <- 127.0.0.1:62204: CONNECT (player_id Alice)
18:58:55 [session-127.0.0.1:62204] INFO FSM T2  WAITING_FOR_PLAYERS -> WAITING_FOR_PLAYERS: Alice registered as PLAYER_1 (X)
18:58:55 [session-127.0.0.1:62204] INFO -> Alice: LOBBY_WAIT (Waiting for an opponent...)
18:58:56 [MainThread] INFO Accepted connection from 127.0.0.1:62205 (thread session-127.0.0.1:62205)
18:58:57 [session-127.0.0.1:62205] INFO <- 127.0.0.1:62205: CONNECT (player_id Bob)
18:58:57 [session-127.0.0.1:62205] INFO FSM T3  WAITING_FOR_PLAYERS -> GAME_START: Bob registered as PLAYER_2 (O)
18:58:57 [session-127.0.0.1:62205] INFO -> Alice: GAME_START (game 1, PLAYER_1, first turn Bob)
18:58:57 [session-127.0.0.1:62205] INFO -> Bob: GAME_START (game 1, PLAYER_2, first turn Bob)
18:58:57 [session-127.0.0.1:62205] INFO -> Alice, Bob: STATE_UPDATE (move 0, turn Bob, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:58:57 [session-127.0.0.1:62205] INFO FSM T5  GAME_START -> PLAYER_TURN: game 1 started, Bob moves first
18:59:00 [session-127.0.0.1:62205] INFO <- Bob: MOVE (3,3)
18:59:00 [session-127.0.0.1:62205] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (3,3)
18:59:00 [session-127.0.0.1:62205] INFO -> Bob: ERROR (OUT_OF_BOUNDS: row and col must be 0, 1, or 2.)
18:59:00 [session-127.0.0.1:62205] INFO FSM T7  EVALUATE_MOVE -> PLAYER_TURN: move rejected with OUT_OF_BOUNDS
18:59:01 [session-127.0.0.1:62205] INFO <- Bob: MOVE (1,1)
18:59:01 [session-127.0.0.1:62205] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (1,1)
18:59:01 [session-127.0.0.1:62205] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: O placed at (1,1)
18:59:01 [session-127.0.0.1:62205] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Alice
18:59:01 [session-127.0.0.1:62205] INFO -> Alice, Bob: STATE_UPDATE (move 1, turn Alice, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:02 [session-127.0.0.1:62204] INFO <- Alice: MOVE (1,1)
18:59:02 [session-127.0.0.1:62204] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Alice plays (1,1)
18:59:02 [session-127.0.0.1:62204] INFO -> Alice: ERROR (CELL_OCCUPIED: Cell (1,1) is already taken.)
18:59:02 [session-127.0.0.1:62204] INFO FSM T7  EVALUATE_MOVE -> PLAYER_TURN: move rejected with CELL_OCCUPIED
18:59:03 [session-127.0.0.1:62204] INFO <- Alice: MOVE (0,0)
18:59:03 [session-127.0.0.1:62204] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Alice plays (0,0)
18:59:03 [session-127.0.0.1:62204] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: X placed at (0,0)
18:59:03 [session-127.0.0.1:62204] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Bob
18:59:03 [session-127.0.0.1:62204] INFO -> Alice, Bob: STATE_UPDATE (move 2, turn Bob, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:05 [session-127.0.0.1:62205] INFO <- Bob: MOVE (0,1)
18:59:05 [session-127.0.0.1:62205] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (0,1)
18:59:05 [session-127.0.0.1:62205] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: O placed at (0,1)
18:59:05 [session-127.0.0.1:62205] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Alice
18:59:05 [session-127.0.0.1:62205] INFO -> Alice, Bob: STATE_UPDATE (move 3, turn Alice, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:06 [session-127.0.0.1:62204] INFO <- Alice: MOVE (2,2)
18:59:06 [session-127.0.0.1:62204] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Alice plays (2,2)
18:59:06 [session-127.0.0.1:62204] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: X placed at (2,2)
18:59:06 [session-127.0.0.1:62204] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Bob
18:59:06 [session-127.0.0.1:62204] INFO -> Alice, Bob: STATE_UPDATE (move 4, turn Bob, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:07 [session-127.0.0.1:62205] INFO <- Bob: MOVE (0,2)
18:59:07 [session-127.0.0.1:62205] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (0,2)
18:59:07 [session-127.0.0.1:62205] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: O placed at (0,2)
18:59:07 [session-127.0.0.1:62205] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Alice
18:59:07 [session-127.0.0.1:62205] INFO -> Alice, Bob: STATE_UPDATE (move 5, turn Alice, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:08 [session-127.0.0.1:62204] INFO <- Alice: MOVE (2,0)
18:59:08 [session-127.0.0.1:62204] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Alice plays (2,0)
18:59:08 [session-127.0.0.1:62204] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: X placed at (2,0)
18:59:08 [session-127.0.0.1:62204] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Bob
18:59:08 [session-127.0.0.1:62204] INFO -> Alice, Bob: STATE_UPDATE (move 6, turn Bob, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:10 [session-127.0.0.1:62205] INFO <- Bob: MOVE (2,1)
18:59:10 [session-127.0.0.1:62205] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (2,1)
18:59:10 [session-127.0.0.1:62205] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: O placed at (2,1)
18:59:10 [session-127.0.0.1:62205] INFO FSM T10 CHECK_WIN_DRAW -> GAME_OVER: Bob wins game 1
18:59:10 [session-127.0.0.1:62205] INFO -> Alice, Bob: STATE_UPDATE (move 7, turn None, scores {'Alice': 0, 'Bob': 1}, draws 0)
18:59:10 [session-127.0.0.1:62205] INFO -> Alice, Bob: GAME_OVER (WIN, winner Bob, scores {'Alice': 0, 'Bob': 1}, draws 0)
18:59:15 [next-game-timer] INFO FSM T17 GAME_OVER -> GAME_START: next-game delay elapsed
18:59:15 [next-game-timer] INFO -> Alice: GAME_START (game 2, PLAYER_1, first turn Alice)
18:59:15 [next-game-timer] INFO -> Bob: GAME_START (game 2, PLAYER_2, first turn Alice)
18:59:15 [next-game-timer] INFO -> Alice, Bob: STATE_UPDATE (move 0, turn Alice, scores {'Alice': 0, 'Bob': 1}, draws 0)
18:59:15 [next-game-timer] INFO FSM T5  GAME_START -> PLAYER_TURN: game 2 started, Alice moves first
18:59:16 [session-127.0.0.1:62204] INFO <- Alice: MOVE (1,1)
18:59:16 [session-127.0.0.1:62204] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Alice plays (1,1)
18:59:16 [session-127.0.0.1:62204] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: X placed at (1,1)
18:59:16 [session-127.0.0.1:62204] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Bob
18:59:16 [session-127.0.0.1:62204] INFO -> Alice, Bob: STATE_UPDATE (move 1, turn Bob, scores {'Alice': 0, 'Bob': 1}, draws 0)
18:59:18 [session-127.0.0.1:62205] INFO <- Bob: DISCONNECT (Player quit)
18:59:18 [session-127.0.0.1:62205] INFO FSM T12 PLAYER_TURN -> GAME_OVER: Bob left mid-game (DISCONNECT)
18:59:18 [session-127.0.0.1:62205] INFO -> Alice: GAME_OVER (FORFEIT, winner Alice, scores {'Alice': 1, 'Bob': 1}, draws 0)
18:59:18 [session-127.0.0.1:62205] INFO FSM T14 GAME_OVER -> CLEANUP: forfeit ends the match
18:59:18 [session-127.0.0.1:62205] INFO FSM T18 CLEANUP -> WAITING_FOR_PLAYERS: Alice is back in the lobby as PLAYER_1 (X)
18:59:18 [session-127.0.0.1:62205] INFO -> Alice: LOBBY_WAIT (Bob left the match. Waiting for a new opponent...)
^C
18:59:20 [MainThread] INFO Ctrl-C received
18:59:20 [MainThread] INFO FSM T21 WAITING_FOR_PLAYERS -> (terminated): server shutdown
18:59:20 [MainThread] INFO Sending SERVER_SHUTDOWN to 1 connection(s)
18:59:20 [session-127.0.0.1:62204] INFO EOF from 127.0.0.1:62204
18:59:20 [MainThread] INFO Server stopped.
```

## 3. Client 1 Console (Alice)

```
$ python3 client.py -i localhost -p 5457
Resolved localhost to 127.0.0.1 via DNS.
Connected to localhost (127.0.0.1) on TCP port 5457.
Type 'help' at any time to see the commands.
Enter your player name: Alice
Registered with the server as 'Alice'.

[Lobby] Waiting for an opponent...
You are Player 1 (X). Waiting for Player 2 to connect...

====================================================
 GAME 1: Alice (X) vs Bob (O)
 You are Player 1 (X). Bob moves first. Time limit: 60 s per move.
====================================================

     0   1   2
  0    |   |  
    ---+---+---
  1    |   |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Bob (Player 2, O) to move...
2 2
It's not your turn. Waiting for Bob...

Bob played O at row 1, col 1.
     0   1   2
  0    |   |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are X. Enter row and column (0-2), e.g. '1 2', or 'quit':
1 1
[Server] CELL_OCCUPIED: Cell (1,1) is already taken.
>> Your turn! You are X. Enter row and column (0-2), e.g. '1 2', or 'quit':
0 0

You played X at row 0, col 0.
     0   1   2
  0  X |   |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Bob (Player 2, O) to move...

Bob played O at row 0, col 1.
     0   1   2
  0  X | O |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are X. Enter row and column (0-2), e.g. '1 2', or 'quit':
2 2

You played X at row 2, col 2.
     0   1   2
  0  X | O |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Bob (Player 2, O) to move...

Bob played O at row 0, col 2.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are X. Enter row and column (0-2), e.g. '1 2', or 'quit':
2 0

You played X at row 2, col 0.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2  X |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Bob (Player 2, O) to move...

Bob played O at row 2, col 1.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2  X | O | X
Score: Alice (X) 0 | Bob (O) 1 | Draws 0

****************************************************
 GAME OVER: Bob wins.
 Winning line: (0,1)  (1,1)  (2,1)
 Score: Alice (X) 0 | Bob (O) 1 | Draws 0
****************************************************
Next game starts in 5 s. Type 'quit' to leave.

====================================================
 GAME 2: Alice (X) vs Bob (O)
 You are Player 1 (X). Alice moves first. Time limit: 60 s per move.
====================================================

     0   1   2
  0    |   |  
    ---+---+---
  1    |   |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 1 | Draws 0
>> Your turn! You are X. Enter row and column (0-2), e.g. '1 2', or 'quit':
1 1

You played X at row 1, col 1.
     0   1   2
  0    |   |  
    ---+---+---
  1    | X |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 1 | Draws 0
Waiting for Bob (Player 2, O) to move...

****************************************************
 GAME OVER: Your opponent left (they quit). You win by forfeit!
 Score: Alice (X) 1 | Bob (O) 1 | Draws 0
****************************************************
Returning to the lobby...

[Lobby] Bob left the match. Waiting for a new opponent...
You are Player 1 (X). Waiting for Player 2 to connect...
[Server] SERVER_SHUTDOWN: Server is shutting down.
The server ended the connection.
```

Alice's client exits with status 1 at the end because the server, not the player, ended the session.

## 4. Client 2 Console (Bob)

```
$ python3 client.py -i localhost -p 5457
Resolved localhost to 127.0.0.1 via DNS.
Connected to localhost (127.0.0.1) on TCP port 5457.
Type 'help' at any time to see the commands.
Enter your player name: Bob
Registered with the server as 'Bob'.

====================================================
 GAME 1: Bob (O) vs Alice (X)
 You are Player 2 (O). Bob moves first. Time limit: 60 s per move.
====================================================

     0   1   2
  0    |   |  
    ---+---+---
  1    |   |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
3 3
[Server] OUT_OF_BOUNDS: row and col must be 0, 1, or 2.
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
1 1

You played O at row 1, col 1.
     0   1   2
  0    |   |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Alice (Player 1, X) to move...

Alice played X at row 0, col 0.
     0   1   2
  0  X |   |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
0 1

You played O at row 0, col 1.
     0   1   2
  0  X | O |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Alice (Player 1, X) to move...

Alice played X at row 2, col 2.
     0   1   2
  0  X | O |  
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
0 2

You played O at row 0, col 2.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2    |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
Waiting for Alice (Player 1, X) to move...

Alice played X at row 2, col 0.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2  X |   | X
Score: Alice (X) 0 | Bob (O) 0 | Draws 0
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
2 1

You played O at row 2, col 1.
     0   1   2
  0  X | O | O
    ---+---+---
  1    | O |  
    ---+---+---
  2  X | O | X
Score: Alice (X) 0 | Bob (O) 1 | Draws 0

****************************************************
 GAME OVER: You win!
 Winning line: (0,1)  (1,1)  (2,1)
 Score: Alice (X) 0 | Bob (O) 1 | Draws 0
****************************************************
Next game starts in 5 s. Type 'quit' to leave.

====================================================
 GAME 2: Bob (O) vs Alice (X)
 You are Player 2 (O). Alice moves first. Time limit: 60 s per move.
====================================================

     0   1   2
  0    |   |  
    ---+---+---
  1    |   |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 1 | Draws 0
Waiting for Alice (Player 1, X) to move...

Alice played X at row 1, col 1.
     0   1   2
  0    |   |  
    ---+---+---
  1    | X |  
    ---+---+---
  2    |   |  
Score: Alice (X) 0 | Bob (O) 1 | Draws 0
>> Your turn! You are O. Enter row and column (0-2), e.g. '1 2', or 'quit':
quit
Leaving the game...
You left the game. Goodbye!
```

## 5. Command-Line Checks

Help output, usage errors (missing or out-of-range arguments), the DNS failure path, and a refused connection. The exit status of each command is shown after it. `server.lira.edu` cannot be resolved on this Mac because the CML router's DNS (Sprint 4) is not available here, so this run shows the graceful DNS failure path that Sprint 3 requires.

```
$ python3 server.py -h
usage: server.py [-h] -p PORT [-v]

Tic-Tac-Toe game server. Listens on all interfaces (0.0.0.0) and hosts one two-player game room.

options:
  -h, --help            show this help message and exit
  -p PORT, --port PORT  TCP port to listen on (1024-65535)
  -v, --verbose         also log every raw JSON frame sent and received

example:
  python3 server.py -p 5457
[exit status: 0]

$ python3 client.py -h
usage: client.py [-h] -i SERVER_HOSTNAME_OR_IP -p PORT

Tic-Tac-Toe client. Connects to a game server over TCP.

options:
  -h, --help            show this help message and exit
  -i SERVER_HOSTNAME_OR_IP
                        server DNS hostname or IPv4 address
  -p PORT, --port PORT  server TCP port (1024-65535)

examples:
  python3 client.py -i server.lira.edu -p 5457
  python3 client.py -i localhost -p 5457
[exit status: 0]

$ python3 server.py
usage: server.py [-h] -p PORT [-v]
server.py: error: the following arguments are required: -p/--port
Run 'python3 server.py -h' for help.
[exit status: 2]

$ python3 server.py -p 80
usage: server.py [-h] -p PORT [-v]
server.py: error: argument -p/--port: invalid port 80: use a number from 1024 to 65535
Run 'python3 server.py -h' for help.
[exit status: 2]

$ python3 client.py -i localhost
usage: client.py [-h] -i SERVER_HOSTNAME_OR_IP -p PORT
client.py: error: the following arguments are required: -p/--port
Run 'python3 client.py -h' for help.
[exit status: 2]

$ python3 client.py -i localhost -p 99999
usage: client.py [-h] -i SERVER_HOSTNAME_OR_IP -p PORT
client.py: error: argument -p/--port: invalid port 99999: use a number from 1024 to 65535
Run 'python3 client.py -h' for help.
[exit status: 2]

$ python3 client.py -i server.lira.edu -p 5457
[ERROR] Unable to resolve DNS hostname 'server.lira.edu'.
Please check your Cisco router DNS configuration ('ip dns server' / 'ip host') or verify domain spelling.
[exit status: 1]

$ python3 client.py -i 127.0.0.1 -p 5457
Server address: 127.0.0.1
[ERROR] Could not connect to 127.0.0.1 (127.0.0.1) port 5457: connection refused. Is the server running?
[exit status: 1]
```

## 6. Wire-Level View (server `-v`)

A shorter, separate session, run with the server's `-v` flag, which also logs every raw frame. Each `recv`/`send` line is one newline-delimited JSON frame exactly as it crossed the TCP stream (blueprint section 2): compact JSON with one `\n` at the end. Both clients again connected to `localhost`.

```
$ python3 server.py -p 5459 -v
18:59:58 [MainThread] INFO Tic-Tac-Toe server listening on 0.0.0.0:5459 (TCP). Press Ctrl-C to stop.
18:59:58 [MainThread] INFO FSM T1  INIT -> WAITING_FOR_PLAYERS: server started and listening
18:59:58 [MainThread] INFO Accepted connection from 127.0.0.1:62292 (thread session-127.0.0.1:62292)
18:59:58 [session-127.0.0.1:62292] DEBUG recv 127.0.0.1:62292: {"msg_type":"CONNECT","player_id":"Alice","timestamp":1794794398}
18:59:58 [session-127.0.0.1:62292] INFO <- 127.0.0.1:62292: CONNECT (player_id Alice)
18:59:58 [session-127.0.0.1:62292] INFO FSM T2  WAITING_FOR_PLAYERS -> WAITING_FOR_PLAYERS: Alice registered as PLAYER_1 (X)
18:59:58 [session-127.0.0.1:62292] INFO -> Alice: LOBBY_WAIT (Waiting for an opponent...)
18:59:58 [session-127.0.0.1:62292] DEBUG send Alice: {"msg_type":"LOBBY_WAIT","player_id":"SERVER","payload":{"players_connected":1,"players_required":2,"message":"Waiting for an opponent..."},"timestamp":1794794398}
18:59:58 [MainThread] INFO Accepted connection from 127.0.0.1:62293 (thread session-127.0.0.1:62293)
18:59:58 [session-127.0.0.1:62293] DEBUG recv 127.0.0.1:62293: {"msg_type":"CONNECT","player_id":"Bob","timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO <- 127.0.0.1:62293: CONNECT (player_id Bob)
18:59:58 [session-127.0.0.1:62293] INFO FSM T3  WAITING_FOR_PLAYERS -> GAME_START: Bob registered as PLAYER_2 (O)
18:59:58 [session-127.0.0.1:62293] INFO -> Alice: GAME_START (game 1, PLAYER_1, first turn Bob)
18:59:58 [session-127.0.0.1:62293] DEBUG send Alice: {"msg_type":"GAME_START","player_id":"SERVER","payload":{"game_number":1,"your_role":"PLAYER_1","players":{"PLAYER_1":{"player_id":"Alice","symbol":"X"},"PLAYER_2":{"player_id":"Bob","symbol":"O"}},"first_turn":"Bob","turn_timeout_s":60},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO -> Bob: GAME_START (game 1, PLAYER_2, first turn Bob)
18:59:58 [session-127.0.0.1:62293] DEBUG send Bob: {"msg_type":"GAME_START","player_id":"SERVER","payload":{"game_number":1,"your_role":"PLAYER_2","players":{"PLAYER_1":{"player_id":"Alice","symbol":"X"},"PLAYER_2":{"player_id":"Bob","symbol":"O"}},"first_turn":"Bob","turn_timeout_s":60},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO -> Alice, Bob: STATE_UPDATE (move 0, turn Bob, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:58 [session-127.0.0.1:62293] DEBUG send Alice: {"msg_type":"STATE_UPDATE","player_id":"SERVER","payload":{"board":[["-","-","-"],["-","-","-"],["-","-","-"]],"current_turn":"Bob","move_number":0,"last_move":null,"scores":{"Alice":0,"Bob":0},"draws":0},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] DEBUG send Bob: {"msg_type":"STATE_UPDATE","player_id":"SERVER","payload":{"board":[["-","-","-"],["-","-","-"],["-","-","-"]],"current_turn":"Bob","move_number":0,"last_move":null,"scores":{"Alice":0,"Bob":0},"draws":0},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO FSM T5  GAME_START -> PLAYER_TURN: game 1 started, Bob moves first
18:59:58 [session-127.0.0.1:62293] DEBUG recv Bob: {"msg_type":"MOVE","player_id":"Bob","payload":{"row":1,"col":1},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO <- Bob: MOVE (1,1)
18:59:58 [session-127.0.0.1:62293] INFO FSM T6  PLAYER_TURN -> EVALUATE_MOVE: Bob plays (1,1)
18:59:58 [session-127.0.0.1:62293] INFO FSM T8  EVALUATE_MOVE -> CHECK_WIN_DRAW: O placed at (1,1)
18:59:58 [session-127.0.0.1:62293] INFO FSM T9  CHECK_WIN_DRAW -> PLAYER_TURN: turn passes to Alice
18:59:58 [session-127.0.0.1:62293] INFO -> Alice, Bob: STATE_UPDATE (move 1, turn Alice, scores {'Alice': 0, 'Bob': 0}, draws 0)
18:59:58 [session-127.0.0.1:62293] DEBUG send Alice: {"msg_type":"STATE_UPDATE","player_id":"SERVER","payload":{"board":[["-","-","-"],["-","O","-"],["-","-","-"]],"current_turn":"Alice","move_number":1,"last_move":{"player_id":"Bob","symbol":"O","row":1,"col":1},"scores":{"Alice":0,"Bob":0},"draws":0},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] DEBUG send Bob: {"msg_type":"STATE_UPDATE","player_id":"SERVER","payload":{"board":[["-","-","-"],["-","O","-"],["-","-","-"]],"current_turn":"Alice","move_number":1,"last_move":{"player_id":"Bob","symbol":"O","row":1,"col":1},"scores":{"Alice":0,"Bob":0},"draws":0},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] DEBUG recv Bob: {"msg_type":"DISCONNECT","player_id":"Bob","payload":{"reason":"Player quit"},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO <- Bob: DISCONNECT (Player quit)
18:59:58 [session-127.0.0.1:62293] INFO FSM T12 PLAYER_TURN -> GAME_OVER: Bob left mid-game (DISCONNECT)
18:59:58 [session-127.0.0.1:62293] INFO -> Alice: GAME_OVER (FORFEIT, winner Alice, scores {'Alice': 1, 'Bob': 0}, draws 0)
18:59:58 [session-127.0.0.1:62293] DEBUG send Alice: {"msg_type":"GAME_OVER","player_id":"SERVER","payload":{"result":"FORFEIT","winner":"Alice","winning_line":null,"forfeit_reason":"DISCONNECT","scores":{"Alice":1,"Bob":0},"draws":0,"next_game_in_s":null},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62293] INFO FSM T14 GAME_OVER -> CLEANUP: forfeit ends the match
18:59:58 [session-127.0.0.1:62293] INFO FSM T18 CLEANUP -> WAITING_FOR_PLAYERS: Alice is back in the lobby as PLAYER_1 (X)
18:59:58 [session-127.0.0.1:62293] INFO -> Alice: LOBBY_WAIT (Bob left the match. Waiting for a new opponent...)
18:59:58 [session-127.0.0.1:62293] DEBUG send Alice: {"msg_type":"LOBBY_WAIT","player_id":"SERVER","payload":{"players_connected":1,"players_required":2,"message":"Bob left the match. Waiting for a new opponent..."},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62292] DEBUG recv Alice: {"msg_type":"DISCONNECT","player_id":"Alice","payload":{"reason":"Player quit"},"timestamp":1794794398}
18:59:58 [session-127.0.0.1:62292] INFO <- Alice: DISCONNECT (Player quit)
18:59:58 [session-127.0.0.1:62292] INFO FSM T4  WAITING_FOR_PLAYERS -> WAITING_FOR_PLAYERS: Alice left the lobby (DISCONNECT)
^C
18:59:59 [MainThread] INFO Ctrl-C received
18:59:59 [MainThread] INFO FSM T21 WAITING_FOR_PLAYERS -> (terminated): server shutdown
18:59:59 [MainThread] INFO Sending SERVER_SHUTDOWN to 0 connection(s)
18:59:59 [MainThread] INFO Server stopped.
```

## 7. Code Style and Automated Tests

PEP 8 is checked with flake8. No output means no warnings:

```
$ python3 -m flake8 .
[exit status: 0]
```

The test suite runs the real code. The protocol tests rebuild every example in the blueprint byte for byte and replay the coalescing and fragmentation cases. The server tests drive the real server over TCP on 127.0.0.1: they replay the blueprint's full session transcript, check every error, forfeit, and timeout path, and flood the server with simultaneous moves from two threads to verify the lock. The command-line tests run `client.py` and `server.py` as real processes. Result: **Ran 53 tests in 10.027s, OK**.

<details>
<summary>Full test output</summary>

```
$ python3 -m unittest -v
test_bad_port_numbers_are_rejected (tests.test_cli.ClientCliTests.test_bad_port_numbers_are_rejected) ... ok
test_connection_refused_is_graceful (tests.test_cli.ClientCliTests.test_connection_refused_is_graceful) ... ok
test_dns_failure_is_graceful (tests.test_cli.ClientCliTests.test_dns_failure_is_graceful) ... ok
test_help (tests.test_cli.ClientCliTests.test_help) ... ok
test_missing_arguments_show_usage (tests.test_cli.ClientCliTests.test_missing_arguments_show_usage) ... ok
test_real_client_registers_waits_and_quits (tests.test_cli.EndToEndTest.test_real_client_registers_waits_and_quits) ... ok
test_help (tests.test_cli.ServerCliTests.test_help) ... ok
test_missing_port_shows_usage (tests.test_cli.ServerCliTests.test_missing_port_shows_usage) ... ok
test_port_already_in_use (tests.test_cli.ServerCliTests.test_port_already_in_use) ... ok
test_port_out_of_range (tests.test_cli.ServerCliTests.test_port_out_of_range) ... ok
test_render_board (tests.test_client.DisplayTests.test_render_board) ... ok
test_turn_status_scores_and_out_of_turn_guard (tests.test_client.DisplayTests.test_turn_status_scores_and_out_of_turn_guard) ... ok
test_hostname_is_resolved_not_hardcoded (tests.test_client.DnsTests.test_hostname_is_resolved_not_hardcoded) ... ok
test_unresolvable_hostname_exits_cleanly_with_status_1 (tests.test_client.DnsTests.test_unresolvable_hostname_exits_cleanly_with_status_1) ... ok
test_parse_move (tests.test_client.InputTests.test_parse_move) ... ok
test_alias_rules (tests.test_protocol.AliasTests.test_alias_rules) ... ok
test_newline_in_alias_stays_one_frame_and_is_rejected (tests.test_protocol.AliasTests.test_newline_in_alias_stays_one_frame_and_is_rejected) ... ok
test_every_section_8_transcript_message (tests.test_protocol.EncodingTests.test_every_section_8_transcript_message) ... ok
test_frame_has_exactly_one_delimiter (tests.test_protocol.EncodingTests.test_frame_has_exactly_one_delimiter) ... ok
test_section_4_wire_forms (tests.test_protocol.EncodingTests.test_section_4_wire_forms) ... ok
test_coalescing_and_fragmentation_give_the_same_two_frames (tests.test_protocol.FramingTests.test_coalescing_and_fragmentation_give_the_same_two_frames) ... ok
test_complete_but_oversized_line_is_rejected (tests.test_protocol.FramingTests.test_complete_but_oversized_line_is_rejected) ... ok
test_crlf_and_blank_lines_are_tolerated (tests.test_protocol.FramingTests.test_crlf_and_blank_lines_are_tolerated) ... ok
test_largest_legal_frame_is_accepted (tests.test_protocol.FramingTests.test_largest_legal_frame_is_accepted) ... ok
test_no_delimiter_within_the_limit_is_rejected (tests.test_protocol.FramingTests.test_no_delimiter_within_the_limit_is_rejected) ... ok
test_partial_frame_stays_buffered_until_its_delimiter (tests.test_protocol.FramingTests.test_partial_frame_stays_buffered_until_its_delimiter) ... ok
test_connect_alias_is_validated (tests.test_protocol.ParserTests.test_connect_alias_is_validated) ... ok
test_disconnect_reason (tests.test_protocol.ParserTests.test_disconnect_reason) ... ok
test_envelope_field_types (tests.test_protocol.ParserTests.test_envelope_field_types) ... ok
test_identity_comes_from_the_socket (tests.test_protocol.ParserTests.test_identity_comes_from_the_socket) ... ok
test_malformed_frames (tests.test_protocol.ParserTests.test_malformed_frames) ... ok
test_move_payload_types (tests.test_protocol.ParserTests.test_move_payload_types) ... ok
test_range_is_not_checked_by_the_parser (tests.test_protocol.ParserTests.test_range_is_not_checked_by_the_parser) ... ok
test_unknown_fields_are_ignored (tests.test_protocol.ParserTests.test_unknown_fields_are_ignored) ... ok
test_unknown_message_types (tests.test_protocol.ParserTests.test_unknown_message_types) ... ok
test_broken_server_messages_are_rejected (tests.test_protocol.ServerMessageTests.test_broken_server_messages_are_rejected) ... ok
test_every_blueprint_server_message_is_accepted (tests.test_protocol.ServerMessageTests.test_every_blueprint_server_message_is_accepted) ... ok
test_full_session_matches_blueprint_section_8_5 (tests.test_server.BlueprintSessionTest.test_full_session_matches_blueprint_section_8_5)
Replay B 8.5: every server message must match (timestamps aside). ... ok
test_simultaneous_moves_keep_both_clients_in_sync (tests.test_server.ConcurrencyTest.test_simultaneous_moves_keep_both_clients_in_sync)
Both players flood the server with moves from two threads. ... ok
test_closing_without_disconnect_is_connection_lost (tests.test_server.DisconnectTests.test_closing_without_disconnect_is_connection_lost) ... ok
test_graceful_disconnect_is_a_forfeit_and_resets_the_match (tests.test_server.DisconnectTests.test_graceful_disconnect_is_a_forfeit_and_resets_the_match) ... ok
test_leaving_between_games_is_not_a_forfeit (tests.test_server.DisconnectTests.test_leaving_between_games_is_not_a_forfeit) ... ok
test_oversized_frame_is_fatal_and_a_forfeit (tests.test_server.DisconnectTests.test_oversized_frame_is_fatal_and_a_forfeit) ... ok
test_partial_frame_at_eof_is_never_applied (tests.test_server.DisconnectTests.test_partial_frame_at_eof_is_never_applied) ... ok
test_server_shutdown_notifies_every_client (tests.test_server.DisconnectTests.test_server_shutdown_notifies_every_client) ... ok
test_tcp_reset_is_connection_lost (tests.test_server.DisconnectTests.test_tcp_reset_is_connection_lost) ... ok
test_turn_timeout_forfeits_the_silent_player (tests.test_server.DisconnectTests.test_turn_timeout_forfeits_the_silent_player) ... ok
test_draw (tests.test_server.MoveTests.test_draw) ... ok
test_invalid_and_out_of_turn_moves_change_nothing (tests.test_server.MoveTests.test_invalid_and_out_of_turn_moves_change_nothing) ... ok
test_win_then_next_game_alternates_the_first_turn (tests.test_server.MoveTests.test_win_then_next_game_alternates_the_first_turn) ... ok
test_connections_beyond_max_sessions_are_turned_away (tests.test_server.RegistrationTests.test_connections_beyond_max_sessions_are_turned_away) ... ok
test_idle_connection_does_not_block_other_clients (tests.test_server.RegistrationTests.test_idle_connection_does_not_block_other_clients) ... ok
test_name_taken_invalid_name_and_room_full (tests.test_server.RegistrationTests.test_name_taken_invalid_name_and_room_full) ... ok

----------------------------------------------------------------------
Ran 53 tests in 10.027s

OK
[exit status: 0]
```

</details>

## 8. What This Log Demonstrates

| Sprint 3 rubric criterion | Evidence |
|---|---|
| **1. CLI argument parsing & usage** (20) | The consoles start with `python3 server.py -p 5457` and `python3 client.py -i localhost -p 5457`. Section 5 shows `-h` for both programs, a missing `-p`, and out-of-range ports (80, 99999), each rejected with the usage line and exit status 2. The server listens on `0.0.0.0`. |
| **2. DNS hostname resolution** (20) | Both clients look up a hostname rather than using a hard-coded IP (`Resolved localhost to 127.0.0.1 via DNS.`). Section 5: the unresolvable `server.lira.edu` produces the required `[ERROR] Unable to resolve DNS hostname ...` message and exit status 1, with no traceback. |
| **3. TCP framing & serialization** (25) | Every message is one compact JSON object followed by `\n` (section 6). Both sides decode and validate every frame; rejected moves come back as structured `ERROR` messages. The section 7 tests replay the blueprint's coalescing and fragmentation cases. |
| **4. Concurrency & multiplayer FSM** (25) | Two session threads serve the two clients at once (section 2). Every transition is logged with its T-number. Out-of-turn and invalid moves are rejected without changing the board. Each `STATE_UPDATE` is broadcast to both players. Scores carry over into game 2, and a mid-game quit is handled as a forfeit with cleanup. |
| **5. Code quality & execution log** (10) | This log was recorded on localhost. flake8 reports no PEP 8 warnings, and all automated tests pass (section 7). |
