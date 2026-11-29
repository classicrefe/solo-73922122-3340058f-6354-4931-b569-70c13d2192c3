"""Two-sided numbered card release service.

Rules implemented (see README for the full write-up):

* Per paper number we store the front-up and back-up number matrices.  The back
  is aligned to the front with an approved left-right or top-bottom flip.
  A cell is a cell of the paper as cut, so cells are named by row and column
  (``R1C1``) rather than by the number they happen to print.
* With an undecided flip a cell may only be released when BOTH flips prove the
  same number on both faces.
* A release covers a paper number plus a list of cells and yields one order
  number.  A single failed cell, a duplicate number inside the order, or a
  same-number card still out there returns the whole order.
* After a matrix or flip correction every out card that can no longer be proven
  to still carry its released front/back numbers is put on the retraction list.
  Retractions are never closed automatically, even by a later revert.
* A same-number reprint may only be released after destruction is confirmed
  against the original order number and cell.
* All mutating requests run in a single ``BEGIN IMMEDIATE`` transaction, so
  concurrent corrections, destruction confirmations and releases take effect in
  the order their transactions commit.

The number a card is released under is looked up at release time with
``GET /papers/{paper_no}/cells/{cell}`` / the status endpoint, so no client has
to guess how a flip maps cells.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from . import db, rules, schemas

AUTO_SERIAL_PREFIX = "SN"


# --------------------------------------------------------------------------- #
# App wiring
# --------------------------------------------------------------------------- #

@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="双面编号卡放行系统",
    version="1.0.0",
    description=(
        "印房裁切双面编号卡前的逐格校验、整单放行、追回与补印接口。\n\n"
        "- 录入：`POST /papers`，录入纸号与正/背两面各自朝上时的号码矩阵。\n"
        "- 查询：`GET /papers/{paper_no}/status`，列出当前可放行格与须追回的原单+格号。\n"
        "- 放行：`POST /papers/{paper_no}/orders`，按纸号+正面格号整单放行。\n"
        "- 更正：`PUT /papers/{paper_no}/matrices` / `PUT /papers/{paper_no}/flip`。\n"
        "- 销毁：`POST /papers/{paper_no}/destructions`，凭原单号+格号确认销毁。\n"
        "- 补印：`POST /papers/{paper_no}/reprints`，销毁确认后放行同号补印件。\n\n"
        "所有变更（更正、确认销毁、放行）按落库先后生效。"
    ),
    lifespan=lifespan,
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _err(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    detail = {"error": code, "message": message, **extra}
    return HTTPException(status_code=status, detail=detail)


def _get_paper(conn: Any, paper_no: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM papers WHERE paper_no = ?", (paper_no,)).fetchone()
    if row is None:
        raise _err(404, "paper_not_found", f"纸号 {paper_no!r} 不存在")
    return db.row_to_paper(row)


def _check_matrices(front: Any, back: Any) -> tuple[list[list[str]], list[list[str]]]:
    try:
        f = rules.validate_matrix(front, "正面")
        b = rules.validate_matrix(back, "背面")
    except ValueError as exc:
        raise _err(422, "invalid_matrix", str(exc)) from exc
    if rules.matrix_shape(f) != rules.matrix_shape(b):
        raise _err(
            422,
            "shape_mismatch",
            f"正背矩阵尺寸必须一致：正面 {rules.matrix_shape(f)}，背面 {rules.matrix_shape(b)}",
        )
    return f, b


def _paper_out(paper: dict[str, Any]) -> schemas.PaperOut:
    rows, cols = rules.matrix_shape(paper["front_matrix"])
    return schemas.PaperOut(
        paper_no=paper["paper_no"],
        front_matrix=paper["front_matrix"],
        back_matrix=paper["back_matrix"],
        flip=paper["flip"],
        rows=rows,
        cols=cols,
        updated_seq=paper["updated_seq"],
        created_at=paper["created_at"],
        updated_at=paper["updated_at"],
    )


def _card_numbers(paper: dict[str, Any], card: Any) -> set[str]:
    """Numbers physically printed on this out card.

    A correction rewrites the records, not the physical card, so the card
    carries exactly the numbers it was released with.  The retraction list is
    what tracks cards whose records no longer prove those numbers.
    """
    return {str(card["origin_front"]), str(card["origin_back"])}


def _card_out(card: Any) -> schemas.CardOut:
    return schemas.CardOut(
        serial=card["serial"],
        cell=card["cell"],
        order_no=card["order_no"],
        origin_front=card["origin_front"],
        origin_back=card["origin_back"],
        origin_flip=card["origin_flip"],
        status=card["status"],
        source=card.get("source", "order"),
    )


def _cards_for_order(conn: Any, paper: dict[str, Any], order_no: str) -> list[schemas.CardOut]:
    rows = conn.execute(
        "SELECT * FROM issued_cards WHERE paper_no = ? AND order_no = ? ORDER BY serial",
        (paper["paper_no"], order_no),
    ).fetchall()
    out = []
    for row in rows:
        card = db.row_to_card(row)
        repl = conn.execute(
            "SELECT 1 FROM replacements WHERE replacement_serial = ?", (card["serial"],)
        ).fetchone()
        card["source"] = "replacement" if repl else "order"
        out.append(_card_out(card))
    return out


def _order_out(conn: Any, paper: dict[str, Any], row: Any) -> schemas.OrderOut:
    reason: Any = row["reason"]
    if reason:
        try:
            reason = json.loads(reason)
        except (TypeError, ValueError):
            pass
    return schemas.OrderOut(
        order_no=row["order_no"],
        paper_no=row["paper_no"],
        status=row["status"],
        flip=row["flip"],
        cells=json.loads(row["cells"]),
        numbers=json.loads(row["numbers"]),
        cards=_cards_for_order(conn, paper, row["order_no"]),
        reason=reason,
        seq=row["seq"],
        created_at=row["created_at"],
    )


def _retraction_out(row: Any) -> schemas.RetractionOut:
    ret = db.row_to_retraction(row)
    return schemas.RetractionOut(
        serial=ret["serial"],
        paper_no=ret["paper_no"],
        original_order_no=ret["original_order_no"],
        cell=ret["cell"],
        origin_flip=ret["origin_flip"],
        origin_numbers=ret["origin_numbers"],
        reason=ret["reason"],
        status=ret["status"],
        created_seq=ret["created_seq"],
        created_at=ret["created_at"],
    )


def _out_cards(conn: Any, paper_no: str, status: str = "out") -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM issued_cards WHERE paper_no = ? AND status = ? ORDER BY issued_seq",
        (paper_no, status),
    ).fetchall()
    return [db.row_to_card(r) for r in rows]


def _cell_verdict(paper: dict[str, Any], cell: str) -> dict[str, Any]:
    """Flip/face verdict with structured errors turned into HTTP errors."""
    try:
        cell = rules.normalize_cell(cell)
    except ValueError as exc:
        raise _err(422, "invalid_cell", str(exc)) from exc
    if not rules.cell_in_bounds(cell, *rules.matrix_shape(paper["front_matrix"])):
        raise _err(
            422,
            "cell_out_of_range",
            f"格号 {cell!r} 超出 {rules.matrix_shape(paper['front_matrix'])} 矩阵范围",
        )
    try:
        return rules.cell_verdict(
            paper["front_matrix"], paper["back_matrix"], paper["flip"], cell
        )
    except ValueError as exc:
        raise _err(422, "invalid_cell", str(exc)) from exc


def _release_problems(
    paper: dict[str, Any],
    cells: list[str],
    out_cards: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (verdicts, blockers) for a requested order.

    ``blockers`` entries are JSON friendly dictionaries suitable for an API
    rejection payload.
    """
    blockers: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []

    seen_cells: set[str] = set()
    for raw_cell in cells:
        try:
            cell = rules.normalize_cell(raw_cell)
        except ValueError as exc:
            blockers.append({"code": "invalid_cell", "cell": raw_cell,
                             "message": str(exc)})
            continue
        if cell in seen_cells:
            blockers.append({"code": "duplicate_cell", "cell": cell,
                             "message": f"格号 {cell} 在单内重复"})
            continue
        seen_cells.add(cell)

        try:
            verdict = _cell_verdict(paper, cell)
        except HTTPException as exc:
            blockers.append({"code": "invalid_cell", "cell": cell,
                             "message": exc.detail.get("message", str(exc.detail))})
            continue
        verdicts.append(verdict)

        if not verdict["releasable"]:
            blockers.append({
                "code": "front_back_mismatch",
                "cell": cell,
                "front": verdict["front"],
                "back": verdict["back"],
                "message": "该格两面号码不一致（翻向未定时两种翻法都未证实同号）",
            })
            continue

        number = verdict["front"]
        # A card that is still physically out with this number blocks the
        # release, even if its cell is a different one (e.g. two cells print
        # the same number, or a correction retracted a card that carries it).
        for card in out_cards:
            if number in _card_numbers(paper, card):
                blockers.append({
                    "code": "card_still_out",
                    "cell": cell,
                    "number": number,
                    "reasons": ["same_number"],
                    "serial": card["serial"],
                    "original_order_no": card["order_no"],
                    "original_cell": card["cell"],
                    "message": "同号卡仍在外，整单退回",
                })

    # duplicate numbers inside the order
    number_cells: dict[str, list[str]] = {}
    for verdict in verdicts:
        if verdict["releasable"]:
            number_cells.setdefault(verdict["front"], []).append(verdict["cell"])
    for number, cell_list in number_cells.items():
        if len(cell_list) > 1:
            blockers.append({
                "code": "duplicate_number_in_order",
                "number": number,
                "cells": cell_list,
                "message": f"单内重号 {number}，整单退回",
            })

    return verdicts, blockers


def _record_retractions(
    conn: Any, paper: dict[str, Any], reason: str
) -> list[schemas.RetractionOut]:
    """After a correction, flag every out card that can no longer be proven.

    A card that was already destroyed (or whose retraction was already closed)
    is never re-opened.
    """
    created: list[schemas.RetractionOut] = []
    for card in _out_cards(conn, paper["paper_no"]):
        if card["status"] != "out":
            continue
        existing = conn.execute(
            "SELECT * FROM retractions WHERE serial = ?", (card["serial"],)
        ).fetchone()
        if existing is not None:
            # Never auto-close and never duplicate: the retraction stands even
            # if a later correction makes the card provable again.
            if existing["status"] == "outstanding":
                created.append(_retraction_out(existing))
            continue
        if rules.still_provable(
            paper["front_matrix"],
            paper["back_matrix"],
            paper["flip"],
            card["cell"],
            card["origin_front"],
            card["origin_back"],
        ):
            continue
        seq = db.next_seq(
            conn,
            "retraction_opened",
            paper["paper_no"],
            card["order_no"],
            {"serial": card["serial"], "cell": card["cell"], "reason": reason},
        )
        conn.execute(
            """
            INSERT INTO retractions
                (paper_no, serial, order_no, cell, origin_flip, origin_numbers,
                 reason, status, created_seq)
            VALUES (?,?,?,?,?,?,?, 'outstanding', ?)
            """,
            (
                paper["paper_no"],
                card["serial"],
                card["order_no"],
                card["cell"],
                card["origin_flip"],
                json.dumps([card["origin_front"], card["origin_back"]]),
                reason,
                seq,
            ),
        )
        row = conn.execute(
            "SELECT * FROM retractions WHERE serial = ?", (card["serial"],)
        ).fetchone()
        created.append(_retraction_out(row))
    return created


def _set_paper(
    conn: Any,
    paper: dict[str, Any],
    front: list[list[str]],
    back: list[list[str]],
    flip: str,
    kind: str,
    detail: dict[str, Any],
) -> dict[str, Any]:
    seq = db.next_seq(conn, kind, paper["paper_no"], None, detail)
    conn.execute(
        """
        UPDATE papers SET front_matrix = ?, back_matrix = ?, flip = ?,
                          updated_seq = ?,
                          updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE paper_no = ?
        """,
        (
            json.dumps(front, ensure_ascii=False),
            json.dumps(back, ensure_ascii=False),
            flip,
            seq,
            paper["paper_no"],
        ),
    )
    return _get_paper(conn, paper["paper_no"])


def _valid_serial(conn: Any, serial: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM issued_cards WHERE serial = ?", (serial,)
    ).fetchone() is None


# --------------------------------------------------------------------------- #
# Health / papers
# --------------------------------------------------------------------------- #

@app.get("/health", response_model=schemas.HealthOut, tags=["系统"])
def health() -> schemas.HealthOut:
    try:
        db.init_db()
        with db.get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as exc:  # pragma: no cover - defensive
        return schemas.HealthOut(status="error", database=db.db_path(), detail=str(exc))
    return schemas.HealthOut(status="ok", database=db.db_path())


@app.post("/papers", response_model=schemas.PaperOut, status_code=201, tags=["纸号"])
def create_paper(body: schemas.PaperCreate) -> schemas.PaperOut:
    paper_no = body.paper_no.strip()
    if not paper_no:
        raise _err(422, "invalid_paper_no", "纸号不能为空")
    if body.flip not in (*rules.FLIPS, rules.UNDECIDED):
        raise _err(422, "invalid_flip", f"未知翻向 {body.flip!r}")
    front, back = _check_matrices(body.front_matrix, body.back_matrix)
    db.init_db()
    with db.write_transaction() as conn:
        if conn.execute("SELECT 1 FROM papers WHERE paper_no = ?", (paper_no,)).fetchone():
            raise _err(409, "paper_exists", f"纸号 {paper_no!r} 已存在")
        seq = db.next_seq(conn, "paper_created", paper_no, None,
                          {"flip": body.flip, "rows": len(front), "cols": len(front[0])})
        conn.execute(
            """
            INSERT INTO papers(paper_no, front_matrix, back_matrix, flip, updated_seq)
            VALUES (?,?,?,?,?)
            """,
            (paper_no, json.dumps(front, ensure_ascii=False),
             json.dumps(back, ensure_ascii=False), body.flip, seq),
        )
        paper = _get_paper(conn, paper_no)
    return _paper_out(paper)


@app.get("/papers", response_model=list[schemas.PaperOut], tags=["纸号"])
def list_papers() -> list[schemas.PaperOut]:
    db.init_db()
    with db.read_transaction() as conn:
        rows = conn.execute("SELECT * FROM papers ORDER BY paper_no").fetchall()
        return [_paper_out(db.row_to_paper(r)) for r in rows]


@app.get("/papers/{paper_no}", response_model=schemas.PaperOut, tags=["纸号"])
def get_paper(paper_no: str) -> schemas.PaperOut:
    db.init_db()
    with db.read_transaction() as conn:
        return _paper_out(_get_paper(conn, paper_no))


@app.put("/papers/{paper_no}/matrices", response_model=schemas.PaperOut, tags=["更正"])
def update_matrices(paper_no: str, body: schemas.MatricesUpdate) -> schemas.PaperOut:
    front, back = _check_matrices(body.front_matrix, body.back_matrix)
    db.init_db()
    with db.write_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        changed = (
            paper["front_matrix"] != front or paper["back_matrix"] != back
        )
        paper = _set_paper(
            conn, paper, front, back, paper["flip"], "matrices_corrected",
            {"changed": changed},
        )
        _record_retractions(
            conn, paper, "矩阵更正后，在外卡无法证实两面仍为原放行号码"
        )
        return _paper_out(paper)


@app.put("/papers/{paper_no}/flip", response_model=schemas.PaperOut, tags=["更正"])
def update_flip(paper_no: str, body: schemas.FlipUpdate) -> schemas.PaperOut:
    if body.flip not in (*rules.FLIPS, rules.UNDECIDED):
        raise _err(422, "invalid_flip", f"未知翻向 {body.flip!r}")
    db.init_db()
    with db.write_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        changed = paper["flip"] != body.flip
        paper = _set_paper(
            conn, paper, paper["front_matrix"], paper["back_matrix"], body.flip,
            "flip_corrected",
            {"from": paper["flip"], "to": body.flip, "changed": changed},
        )
        _record_retractions(
            conn, paper, "翻向更正后，在外卡无法证实两面仍为原放行号码"
        )
        return _paper_out(paper)


# --------------------------------------------------------------------------- #
# Status query
# --------------------------------------------------------------------------- #

@app.get("/papers/{paper_no}/status", response_model=schemas.StatusOut, tags=["查询"])
def paper_status(paper_no: str) -> schemas.StatusOut:
    db.init_db()
    with db.read_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        rows, cols = rules.matrix_shape(paper["front_matrix"])
        out_cards = _out_cards(conn, paper_no)
        cells: list[schemas.CellOut] = []
        releasable: list[str] = []
        for cell in rules.candidate_cells(rows, cols):
            verdict = rules.cell_verdict(
                paper["front_matrix"], paper["back_matrix"], paper["flip"], cell
            )
            blockers: list[str] = []
            if not verdict["releasable"]:
                blockers.append("front_back_mismatch")
            else:
                number = verdict["front"]
                for card in out_cards:
                    if number in _card_numbers(paper, card):
                        blockers.append("same_number_card_out")
            can_release = not blockers
            if can_release:
                releasable.append(cell)
            cells.append(schemas.CellOut(
                cell=cell,
                front=verdict["front"],
                back=verdict["back"],
                numbers=verdict["numbers"],
                front_back_match=verdict["releasable"],
                can_release=can_release,
                blockers=sorted(set(blockers)),
            ))
        ret_rows = conn.execute(
            """
            SELECT * FROM retractions WHERE paper_no = ? AND status = 'outstanding'
            ORDER BY created_seq
            """,
            (paper_no,),
        ).fetchall()
        done_rows = conn.execute(
            """
            SELECT * FROM retractions WHERE paper_no = ? AND status = 'destroyed'
            ORDER BY created_seq
            """,
            (paper_no,),
        ).fetchall()
        return schemas.StatusOut(
            paper_no=paper_no,
            flip=paper["flip"],
            rows=rows,
            cols=cols,
            releasable_cells=releasable,
            cells=cells,
            retractions=[_retraction_out(r) for r in ret_rows],
            resolved_retractions=[_retraction_out(r) for r in done_rows],
        )


@app.get("/papers/{paper_no}/cells/{cell}", response_model=schemas.CellOut, tags=["查询"])
def get_cell(paper_no: str, cell: str) -> schemas.CellOut:
    """Per-cell verdict: front/back numbers, whether they match, and whether the
    cell can be released right now (same-number card still out / matrix hold)."""
    db.init_db()
    with db.read_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        try:
            verdict = _cell_verdict(paper, cell)
        except HTTPException as exc:
            raise exc
        canonical = verdict["cell"]
        blockers: list[str] = []
        if not verdict["releasable"]:
            blockers.append("front_back_mismatch")
        else:
            number = verdict["front"]
            for card in _out_cards(conn, paper_no):
                if number in _card_numbers(paper, card):
                    blockers.append("same_number_card_out")
        return schemas.CellOut(
            cell=canonical,
            front=verdict["front"],
            back=verdict["back"],
            numbers=verdict["numbers"],
            front_back_match=verdict["releasable"],
            can_release=not blockers,
            blockers=sorted(set(blockers)),
        )


@app.get("/papers/{paper_no}/retractions", response_model=list[schemas.RetractionOut],
         tags=["查询"])
def list_retractions(
    paper_no: str,
    status: str = Query("outstanding", pattern="^(outstanding|destroyed)$"),
) -> list[schemas.RetractionOut]:
    db.init_db()
    with db.read_transaction() as conn:
        _get_paper(conn, paper_no)
        rows = conn.execute(
            "SELECT * FROM retractions WHERE paper_no = ? AND status = ? ORDER BY created_seq",
            (paper_no, status),
        ).fetchall()
        return [_retraction_out(r) for r in rows]


@app.get("/papers/{paper_no}/events", tags=["查询"])
def list_events(paper_no: str) -> list[dict[str, Any]]:
    db.init_db()
    with db.read_transaction() as conn:
        _get_paper(conn, paper_no)
        rows = conn.execute(
            "SELECT * FROM events WHERE paper_no = ? ORDER BY seq", (paper_no,)
        ).fetchall()
        return [
            {
                "seq": r["seq"],
                "kind": r["kind"],
                "order_no": r["order_no"],
                "detail": json.loads(r["detail"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]


@app.get("/papers/{paper_no}/orders", response_model=list[schemas.OrderOut],
         tags=["查询"])
def list_orders(paper_no: str) -> list[schemas.OrderOut]:
    db.init_db()
    with db.read_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        rows = conn.execute(
            "SELECT * FROM orders WHERE paper_no = ? ORDER BY seq", (paper_no,)
        ).fetchall()
        return [_order_out(conn, paper, r) for r in rows]


@app.get("/orders/{order_no}", response_model=schemas.OrderOut, tags=["查询"])
def get_order(order_no: str) -> schemas.OrderOut:
    db.init_db()
    with db.read_transaction() as conn:
        row = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
        if row is None:
            raise _err(404, "order_not_found", f"单号 {order_no!r} 不存在")
        paper = _get_paper(conn, row["paper_no"])
        return _order_out(conn, paper, row)


# --------------------------------------------------------------------------- #
# Release
# --------------------------------------------------------------------------- #

@app.post("/papers/{paper_no}/orders", response_model=schemas.OrderOut, status_code=201,
          tags=["放行"], responses={409: {"description": "整单退回"}})
def release_order(paper_no: str, body: schemas.ReleaseRequest):
    cells = [c.strip() for c in body.cells]
    db.init_db()
    rejection: dict[str, Any] | None = None
    with db.write_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        out_cards = _out_cards(conn, paper_no)
        verdicts, blockers = _release_problems(paper, cells, out_cards)

        # serial handling
        supplied = dict(body.serials or {})
        problems: list[dict[str, Any]] = list(blockers)
        unknown = sorted(set(supplied) - set(cells))
        if unknown:
            problems.append({
                "code": "serial_for_unknown_cell",
                "cells": unknown,
                "message": "为不在本单内的格号指定了序号",
            })
        used_serials: set[str] = set()
        for cell, serial in supplied.items():
            serial = str(serial).strip()
            if not serial:
                problems.append({"code": "blank_serial", "cell": cell,
                                 "message": "序号不能为空"})
                continue
            if serial in used_serials:
                problems.append({"code": "duplicate_serial_in_order", "serial": serial,
                                 "message": "单内序号重复"})
            used_serials.add(serial)
            if not _valid_serial(conn, serial):
                problems.append({"code": "serial_already_exists", "serial": serial,
                                 "message": "序号已在使用"})

        if problems:
            seq = db.next_seq(conn, "order_returned", paper_no, None,
                              {"cells": cells, "blockers": problems})
            order_no = f"RJ-{seq:08d}"
            conn.execute("UPDATE events SET order_no = ? WHERE seq = ?", (order_no, seq))
            conn.execute(
                """
                INSERT INTO orders(order_no, paper_no, cells, numbers, flip, status,
                                   reason, seq)
                VALUES (?,?,?,?,?,'returned',?,?)
                """,
                (order_no, paper_no, json.dumps(cells, ensure_ascii=False), "[]",
                 paper["flip"], json.dumps(problems, ensure_ascii=False), seq),
            )
            rejection = {
                "order_no": order_no, "paper_no": paper_no, "cells": cells,
                "blockers": problems,
            }
        else:
            seq = db.next_seq(conn, "order_released", paper_no, None,
                              {"cells": cells, "flip": paper["flip"]})
            order_no = f"SO-{seq:08d}"
            conn.execute("UPDATE events SET order_no = ? WHERE seq = ?", (order_no, seq))
            numbers: list[str] = []
            serial_rows: list[tuple[str, str, str, str]] = []
            for index, verdict in enumerate(verdicts):
                cell = verdict["cell"]
                number = verdict["front"]
                numbers.append(number)
                serial = str(supplied.get(cell, "")).strip()
                if not serial:
                    serial = f"{AUTO_SERIAL_PREFIX}-{seq:08d}-{index + 1:02d}"
                # origin numbers: under an undecided flip both candidates matched,
                # so the released back number is the same value as the front.
                back_number = number if paper["flip"] == rules.UNDECIDED else verdict["back"]
                serial_rows.append((serial, cell, number, back_number))

            conn.execute(
                """
                INSERT INTO orders(order_no, paper_no, cells, numbers, flip, status, seq)
                VALUES (?,?,?,?,?,'released',?)
                """,
                (order_no, paper_no,
                 json.dumps([v["cell"] for v in verdicts], ensure_ascii=False),
                 json.dumps(numbers, ensure_ascii=False), paper["flip"], seq),
            )
            for serial, cell, front_number, back_number in serial_rows:
                conn.execute(
                    """
                    INSERT INTO issued_cards(serial, paper_no, cell, order_no,
                                             origin_front, origin_back, origin_flip,
                                             issued_seq, status)
                    VALUES (?,?,?,?,?,?,?,?,'out')
                    """,
                    (serial, paper_no, cell, order_no, front_number, back_number,
                     paper["flip"], seq),
                )
            row = conn.execute(
                "SELECT * FROM orders WHERE order_no = ?", (order_no,)
            ).fetchone()
            result = _order_out(conn, paper, row)

    if rejection is not None:
        raise _err(
            409, "order_returned",
            "整单退回：有一格未通过、单内重号或同格/同号卡仍在外",
            **rejection,
        )
    return result


# --------------------------------------------------------------------------- #
# Destruction confirmation
# --------------------------------------------------------------------------- #

@app.post("/papers/{paper_no}/destructions", response_model=schemas.DestroyOut,
          tags=["追回/补印"])
def confirm_destruction(paper_no: str, body: schemas.DestroyRequest) -> schemas.DestroyOut:
    db.init_db()
    with db.write_transaction() as conn:
        _get_paper(conn, paper_no)
        order = conn.execute(
            "SELECT * FROM orders WHERE order_no = ? AND paper_no = ?",
            (body.original_order_no, paper_no),
        ).fetchone()
        if order is None:
            raise _err(404, "order_not_found",
                       f"纸号 {paper_no!r} 下不存在原单 {body.original_order_no!r}")
        cell = body.original_cell.strip()
        order_cells = json.loads(order["cells"])
        if cell not in order_cells:
            raise _err(422, "cell_not_in_order",
                       f"格号 {cell!r} 不在原单 {body.original_order_no!r} 内")
        card_row = conn.execute(
            "SELECT * FROM issued_cards WHERE order_no = ? AND cell = ?",
            (body.original_order_no, cell),
        ).fetchone()
        if card_row is None:
            raise _err(
                409, "no_issued_card",
                f"原单 {body.original_order_no!r} 格号 {cell!r} 没有已放行的实体卡"
                "（该单可能整单退回），无法确认销毁",
            )
        card = db.row_to_card(card_row)
        if card["status"] == "destroyed":
            raise _err(409, "already_destroyed",
                       f"实体卡 {card['serial']!r} 已确认销毁，不能重复确认")
        seq = db.next_seq(conn, "destruction_confirmed", paper_no,
                          body.original_order_no,
                          {"serial": card["serial"], "cell": cell})
        conn.execute(
            "UPDATE issued_cards SET status = 'destroyed', destroyed_seq = ? WHERE serial = ?",
            (seq, card["serial"]),
        )
        conn.execute(
            """
            INSERT INTO destructions(paper_no, serial, order_no, cell, seq)
            VALUES (?,?,?,?,?)
            """,
            (paper_no, card["serial"], body.original_order_no, cell, seq),
        )
        closed = conn.execute(
            "SELECT 1 FROM retractions WHERE serial = ? AND status = 'outstanding'",
            (card["serial"],),
        ).fetchone()
        conn.execute(
            """
            UPDATE retractions SET status = 'destroyed', destroyed_seq = ?
            WHERE serial = ? AND status = 'outstanding'
            """,
            (seq, card["serial"]),
        )
        return schemas.DestroyOut(
            paper_no=paper_no,
            serial=card["serial"],
            original_order_no=body.original_order_no,
            original_cell=cell,
            seq=seq,
            retraction_closed=closed is not None,
        )


# --------------------------------------------------------------------------- #
# Same-number reprint
# --------------------------------------------------------------------------- #

@app.post("/papers/{paper_no}/reprints", response_model=schemas.ReplacementOut,
          status_code=201, tags=["追回/补印"])
def release_reprint(paper_no: str, body: schemas.ReplacementRequest) -> schemas.ReplacementOut:
    db.init_db()
    with db.write_transaction() as conn:
        paper = _get_paper(conn, paper_no)
        order = conn.execute(
            "SELECT * FROM orders WHERE order_no = ? AND paper_no = ?",
            (body.original_order_no, paper_no),
        ).fetchone()
        if order is None:
            raise _err(404, "order_not_found",
                       f"纸号 {paper_no!r} 下不存在原单 {body.original_order_no!r}")
        cell = body.original_cell.strip()
        if cell not in json.loads(order["cells"]):
            raise _err(422, "cell_not_in_order",
                       f"格号 {cell!r} 不在原单 {body.original_order_no!r} 内")
        card_row = conn.execute(
            "SELECT * FROM issued_cards WHERE order_no = ? AND cell = ?",
            (body.original_order_no, cell),
        ).fetchone()
        if card_row is None:
            raise _err(409, "no_issued_card",
                       f"原单 {body.original_order_no!r} 格号 {cell!r} 没有已放行的实体卡")
        card = db.row_to_card(card_row)
        if card["status"] != "destroyed":
            raise _err(
                409, "destruction_not_confirmed",
                "该卡尚未确认销毁（须凭原单号+格号确认），不能放行同号补印件",
                serial=card["serial"],
            )
        existing_repl = conn.execute(
            """
            SELECT * FROM replacements
            WHERE paper_no = ? AND destroyed_order = ? AND destroyed_cell = ?
            """,
            (paper_no, body.original_order_no, cell),
        ).fetchone()
        if existing_repl is not None:
            raise _err(409, "reprint_already_released",
                       f"原单 {body.original_order_no!r} 格号 {cell!r} 已放行补印件",
                       replacement_order_no=existing_repl["new_order_no"])
        # Any surviving outstanding retraction on this serial must be closed.
        still_retracted = conn.execute(
            "SELECT 1 FROM retractions WHERE serial = ? AND status = 'outstanding'",
            (card["serial"],),
        ).fetchone()
        if still_retracted is not None:
            raise _err(409, "retraction_outstanding",
                       "该卡仍在追回清单中，须先确认销毁")

        verdict = _cell_verdict(paper, cell)
        if not verdict["releasable"]:
            raise _err(
                409, "cell_not_releasable",
                "当前矩阵/翻向下该格两面不同号，不能补印",
                front=verdict["front"], back=verdict["back"],
            )
        number = verdict["front"]
        # Any other card that is still physically out with this number blocks
        # the reprint, including cards issued from other cells.
        for other in _out_cards(conn, paper_no):
            if number in _card_numbers(paper, other):
                raise _err(
                    409, "same_number_card_still_out",
                    f"同号 {number} 的卡 {other['serial']!r} 仍在外，不能补印",
                    serial=other["serial"],
                    original_order_no=other["order_no"],
                    original_cell=other["cell"],
                )
            if other["cell"] == cell:
                raise _err(
                    409, "cell_card_still_out",
                    f"格号 {cell!r} 仍有卡 {other['serial']!r} 在外，不能补印",
                    serial=other["serial"],
                    original_order_no=other["order_no"],
                )

        supplied = (body.serial or "").strip()
        if supplied and not _valid_serial(conn, supplied):
            raise _err(409, "serial_already_exists", f"序号 {supplied!r} 已在使用")
        seq = db.next_seq(conn, "reprint_released", paper_no, None,
                          {"original_order": body.original_order_no, "cell": cell})
        order_no = f"RP-{seq:08d}"
        conn.execute("UPDATE events SET order_no = ? WHERE seq = ?", (order_no, seq))
        serial = supplied or f"RP-{seq:08d}"
        back_number = number if paper["flip"] == rules.UNDECIDED else verdict["back"]
        conn.execute(
            """
            INSERT INTO orders(order_no, paper_no, cells, numbers, flip, status, seq)
            VALUES (?,?,?,?,?,'released',?)
            """,
            (order_no, paper_no, json.dumps([cell]), json.dumps([number]),
             paper["flip"], seq),
        )
        conn.execute(
            """
            INSERT INTO issued_cards(serial, paper_no, cell, order_no,
                                     origin_front, origin_back, origin_flip,
                                     issued_seq, status)
            VALUES (?,?,?,?,?,?,?,?,'out')
            """,
            (serial, paper_no, cell, order_no, number, back_number, paper["flip"], seq),
        )
        conn.execute(
            """
            INSERT INTO replacements(paper_no, destroyed_order, destroyed_cell,
                                     original_serial, replacement_serial,
                                     new_order_no, seq)
            VALUES (?,?,?,?,?,?,?)
            """,
            (paper_no, body.original_order_no, cell, card["serial"], serial,
             order_no, seq),
        )
        order_row = conn.execute(
            "SELECT * FROM orders WHERE order_no = ?", (order_no,)
        ).fetchone()
        return schemas.ReplacementOut(
            order=_order_out(conn, paper, order_row),
            paper_no=paper_no,
            destroyed_order=body.original_order_no,
            destroyed_cell=cell,
            original_serial=card["serial"],
            replacement_serial=serial,
            replacement_seq=seq,
        )
