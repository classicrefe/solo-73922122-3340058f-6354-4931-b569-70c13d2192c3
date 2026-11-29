"""Ordering of concurrent corrections, destruction confirmations and releases.

These tests drive the synchronous endpoints from several threads.  Each
mutating request takes ``BEGIN IMMEDIATE`` on SQLite, so only one can be in its
critical section at a time and the winner is decided by which transaction
obtains the write lock (i.e. commit order).  The assertions below accept every
outcome that is consistent with *some* serialization, and reject every outcome
that could only arise from overlapping state.
"""

import threading

from tests.conftest import make_paper, release, status


FRONT = [["101", "102"], ["103", "104"]]
BACK_LR = [["102", "101"], ["104", "103"]]

CHANGED_FRONT = [["900", "901"], ["902", "903"]]
CHANGED_BACK = [["901", "900"], ["903", "902"]]


def _run_threads(targets):
    barrier = threading.Barrier(len(targets))
    results = [None] * len(targets)

    def wrap(i, fn):
        barrier.wait()
        results[i] = fn()

    threads = [threading.Thread(target=wrap, args=(i, fn))
               for i, fn in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_release_of_same_cell_serializes(client):
    make_paper(client, "P-C1", FRONT, BACK_LR, "left_right")

    results = _run_threads([
        lambda: release(client, "P-C1", ["R1C1"]),
        lambda: release(client, "P-C1", ["R1C1"]),
    ])
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 409], [r.text for r in results]
    st = status(client, "P-C1")
    out_at_cell = [c for c in st["cells"] if c["cell"] == "R1C1"]
    assert out_at_cell[0]["can_release"] is False
    # exactly one card exists for the cell
    orders = client.get("/papers/P-C1/orders").json()
    released = [o for o in orders if o["status"] == "released"]
    assert len(released) == 1
    assert len(released[0]["cards"]) == 1


def test_concurrent_release_and_destruction_serialize(client):
    make_paper(client, "P-C2", FRONT, BACK_LR, "left_right")
    order = release(client, "P-C2", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}

    results = _run_threads([
        lambda: client.post("/papers/P-C2/destructions", json=payload),
        lambda: client.post("/papers/P-C2/destructions", json=payload),
    ])
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    st = status(client, "P-C2")
    assert "R1C1" in st["releasable_cells"]


def test_concurrent_correction_and_release_are_consistent(client):
    for attempt in range(8):
        paper = f"P-C3-{attempt}"
        make_paper(client, paper, FRONT, BACK_LR, "left_right")

        def do_correct():
            return client.put(
                f"/papers/{paper}/matrices",
                json={"front_matrix": CHANGED_FRONT, "back_matrix": CHANGED_BACK},
            )

        def do_release():
            return release(client, paper, ["R1C1"])

        put_resp, rel_resp = _run_threads([do_correct, do_release])
        assert put_resp.status_code == 200
        assert rel_resp.status_code in (201, 409), rel_resp.text

        st = status(client, paper)
        orders = client.get(f"/papers/{paper}/orders").json()
        released = [o for o in orders if o["status"] == "released"]
        retracted = {r["original_order_no"] for r in st["retractions"]}

        if rel_resp.status_code == 201:
            order = rel_resp.json()
            assert len(released) == 1
            if order["numbers"] == ["101"]:
                # release committed before the correction -> must be retracted
                assert order["order_no"] in retracted
            else:
                # correction committed before the release -> released under new
                # records, which still must match the matrices
                assert order["numbers"] == ["900"]
                assert order["order_no"] not in retracted
        else:
            assert released == []
            # order was rejected because it saw the corrected matrix
            codes = {b["code"] for b in rel_resp.json()["detail"]["blockers"]}
            assert "front_back_mismatch" in codes or "card_still_out" in codes


def test_correction_after_destruction_does_not_revive_card(client):
    make_paper(client, "P-C4", FRONT, BACK_LR, "left_right")
    order = release(client, "P-C4", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}

    def do_destroy():
        return client.post("/papers/P-C4/destructions", json=payload)

    def do_correct():
        return client.put(
            "/papers/P-C4/matrices",
            json={"front_matrix": CHANGED_FRONT, "back_matrix": CHANGED_BACK},
        )

    _run_threads([do_destroy, do_correct])
    st = status(client, "P-C4")
    # the destroyed card must never be listed as outstanding
    assert all(r["serial"] != order["cards"][0]["serial"] for r in st["retractions"])
    resolved = {r["serial"] for r in st["resolved_retractions"]}
    outstanding = {r["serial"] for r in st["retractions"]}
    assert not (resolved & outstanding)
    # a same-number reprint of the destroyed original is allowed
    resp = client.post("/papers/P-C4/reprints", json=payload)
    assert resp.status_code in (201, 409), resp.text
    if resp.status_code == 409:
        assert resp.json()["detail"]["error"] in {
            "reprint_already_released", "cell_not_releasable"
        }
