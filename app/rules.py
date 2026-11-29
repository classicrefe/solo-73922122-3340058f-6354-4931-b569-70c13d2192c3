"""Pure geometry and release rules.

Terminology used throughout:
  * A matrix cell is ``R<row>C<col>``.  The "front view" is the matrix recorded
    for the front face with that face up; the "back view" is the matrix recorded
    for the back face with that face up.
  * To line the back up with the front we may flip it left-right (mirror each
    row) or top-bottom (mirror the order of rows).  Nothing rotates.
  * When the flip direction has not been decided, a cell is only releasable if
    BOTH flips land the same number on it.

Nothing in this module touches the database.
"""

from __future__ import annotations

from typing import Any, Sequence

FLIPS = ("left_right", "top_bottom")
UNDECIDED = "undecided"

CellId = str


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def validate_matrix(matrix: Any, label: str) -> list[list[str]]:
    if not isinstance(matrix, list) or not matrix:
        raise ValueError(f"{label} matrix must be a non-empty list of rows")
    width = None
    out: list[list[str]] = []
    for r, row in enumerate(matrix):
        if not isinstance(row, list) or not row:
            raise ValueError(f"{label} matrix row {r + 1} must be a non-empty list")
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise ValueError(
                f"{label} matrix is ragged: row {r + 1} has {len(row)} cells, "
                f"expected {width}"
            )
        norm_row: list[str] = []
        for c, value in enumerate(row):
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise ValueError(
                    f"{label} matrix cell R{r + 1}C{c + 1} must be a string or integer"
                )
            text = str(value).strip()
            if not text:
                raise ValueError(
                    f"{label} matrix cell R{r + 1}C{c + 1} must not be blank"
                )
            norm_row.append(text)
        out.append(norm_row)
    return out


def matrix_shape(matrix: Sequence[Sequence[Any]]) -> tuple[int, int]:
    return len(matrix), len(matrix[0])


# --------------------------------------------------------------------------- #
# Flip geometry
# --------------------------------------------------------------------------- #

def flip_matrix(matrix: Sequence[Sequence[Any]], flip: str) -> list[list[Any]]:
    """Return the back-view matrix re-expressed in front-view coordinates."""
    if flip == "left_right":
        return [list(reversed(row)) for row in matrix]
    if flip == "top_bottom":
        return [list(row) for row in reversed(matrix)]
    raise ValueError(f"unknown flip {flip!r}")


def top_face(matrix: Sequence[Sequence[Any]], cell: CellId) -> Any:
    """The value seen on this face when the face is up, at ``cell``."""
    r, c = parse_cell(cell)
    return matrix[r][c]


def align_cell(
    front_matrix: Sequence[Sequence[Any]],
    back_matrix: Sequence[Sequence[Any]],
    flip: str,
    cell: CellId,
) -> Any:
    """The back number that sits behind ``cell`` when the back is aligned to
    the front using ``flip``."""
    return top_face(flip_matrix(back_matrix, flip), cell)


def candidate_cells(rows: int, cols: int) -> list[CellId]:
    return [f"R{r + 1}C{c + 1}" for r in range(rows) for c in range(cols)]


def parse_cell(cell: str) -> tuple[int, int]:
    """``R1C2`` -> (0, 1).  Raises ValueError on malformed ids."""
    if not isinstance(cell, str) or len(cell) < 4:
        raise ValueError(f"malformed cell id {cell!r}")
    if cell[0].upper() != "R":
        raise ValueError(f"malformed cell id {cell!r}")
    body = cell[1:]
    if "C" not in body.upper():
        raise ValueError(f"malformed cell id {cell!r}")
    upper = body.upper()
    row_text, col_text = upper.split("C", 1)
    if not row_text.isdigit() or not col_text.isdigit():
        raise ValueError(f"malformed cell id {cell!r}")
    r = int(row_text) - 1
    c = int(col_text) - 1
    if r < 0 or c < 0:
        raise ValueError(f"malformed cell id {cell!r}")
    return r, c


def normalize_cell(cell: str) -> CellId:
    """Return the canonical upper-case cell id, validating its shape."""
    if not isinstance(cell, str) or not cell.strip():
        raise ValueError("cell id must be a non-empty string")
    text = cell.strip().upper()
    parse_cell(text)
    return text


def cell_in_bounds(cell: CellId, rows: int, cols: int) -> bool:
    try:
        r, c = parse_cell(cell)
    except ValueError:
        return False
    return 0 <= r < rows and 0 <= c < cols


# --------------------------------------------------------------------------- #
# Release rules
# --------------------------------------------------------------------------- #

def cell_verdict(
    front_matrix: Sequence[Sequence[Any]],
    back_matrix: Sequence[Sequence[Any]],
    flip: str,
    cell: CellId,
) -> dict[str, Any]:
    """Decide one cell.

    Returns ``{"cell", "front", "back", "numbers", "releasable", "reason"}``
    where ``numbers`` is the sorted distinct list of number(s) the aligned card
    can show and ``back`` is the aligned back number (or list of both candidates
    when the flip is undecided).
    """
    (rows, cols) = matrix_shape(front_matrix)
    if len(back_matrix) != rows or len(back_matrix[0]) != cols:
        raise ValueError("front and back matrices must have the same shape")
    if not cell_in_bounds(cell, rows, cols):
        raise ValueError(f"cell {cell!r} is outside the {rows}x{cols} matrix")

    front = top_face(front_matrix, cell)
    if flip == UNDECIDED:
        backs = [align_cell(front_matrix, back_matrix, f, cell) for f in FLIPS]
        releasable = all(b == front for b in backs)
        return {
            "cell": cell,
            "front": front,
            "back": backs,
            "numbers": sorted({front}),
            "releasable": releasable,
            "reason": None
            if releasable
            else "flip undecided and the two flips do not both show the front number",
        }
    if flip not in FLIPS:
        raise ValueError(f"unknown flip {flip!r}")
    back = align_cell(front_matrix, back_matrix, flip, cell)
    releasable = back == front
    return {
        "cell": cell,
        "front": front,
        "back": back,
        "numbers": sorted({front}),
        "releasable": releasable,
        "reason": None if releasable else "front and aligned back numbers differ",
    }


def evaluate_paper(
    front_matrix: Sequence[Sequence[Any]],
    back_matrix: Sequence[Sequence[Any]],
    flip: str,
) -> list[dict[str, Any]]:
    rows, cols = matrix_shape(front_matrix)
    return [cell_verdict(front_matrix, back_matrix, flip, c)
            for c in candidate_cells(rows, cols)]


def current_numbers(
    front_matrix: Sequence[Sequence[Any]],
    back_matrix: Sequence[Sequence[Any]],
    flip: str,
    cell: CellId,
) -> list[str]:
    """All numbers a physical card at ``cell`` can carry under the current
    records.  With an undecided flip that is one candidate per flip."""
    if flip == UNDECIDED:
        return sorted({align_cell(front_matrix, back_matrix, f, cell) for f in FLIPS})
    return [align_cell(front_matrix, back_matrix, flip, cell)]


def still_provable(
    front_matrix: Sequence[Sequence[Any]],
    back_matrix: Sequence[Sequence[Any]],
    flip: str,
    cell: CellId,
    origin_front: str,
    origin_back: str,
) -> bool:
    """Whether the current records still prove this physical card is the card
    that was released: every current face value must equal the released one.
    An undecided flip requires both candidates to match."""
    try:
        fronts = [top_face(front_matrix, cell)]
        backs = current_numbers(front_matrix, back_matrix, flip, cell)
    except (ValueError, IndexError):
        return False
    if fronts != [origin_front]:
        return False
    return backs == [origin_back]
