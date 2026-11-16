"""Pure Tic-Tac-Toe rules: board helpers and win detection.

No networking or threading here, so the rules are easy to test.  The win
check follows FSM spec section 3.6.
"""
from __future__ import annotations

from protocol import EMPTY

# The eight winning lines, in the fixed check order of FSM spec 3.6:
# rows 0-2, columns 0-2, main diagonal, anti-diagonal.  Cells in each line
# are ordered by row and then column, as GAME_OVER.winning_line requires.
_ROWS = [[(r, c) for c in range(3)] for r in range(3)]
_COLUMNS = [[(r, c) for r in range(3)] for c in range(3)]
_DIAGONALS = [[(i, i) for i in range(3)], [(i, 2 - i) for i in range(3)]]
LINES = _ROWS + _COLUMNS + _DIAGONALS


def new_board() -> list[list[str]]:
    """An empty 3x3 board; board[row][col] is "X", "O", or "-"."""
    return [[EMPTY] * 3 for _ in range(3)]


def in_bounds(row: int, col: int) -> bool:
    """True if (row, col) is on the board."""
    return 0 <= row <= 2 and 0 <= col <= 2


def winning_line(board: list[list[str]],
                 symbol: str) -> list[list[int]] | None:
    """The first complete line of symbol as [[r, c], ...], else None."""
    for line in LINES:
        if all(board[r][c] == symbol for r, c in line):
            return [[r, c] for r, c in line]
    return None
