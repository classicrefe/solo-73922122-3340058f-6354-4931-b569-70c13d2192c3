"""Correction -> retraction -> destruction -> same-number reprint."""

from tests.conftest import make_paper, release, status


FRONT = [["101", "102"], ["103", "104"]]
BACK_LR = [["102", "101"], ["104", "103"]]        # matches FRONT under left_right
BACK_LR_PART = [["102", "101"], ["103", "104"]]  # row 2 mismatched under left_right


def _retractions(client, paper_no):
    return status(client, paper_no)["retractions"]


def test_correction_marks_unprovable_card_for_retraction(client):
    make_paper(client, "P-R1", FRONT, BACK_LR, "left_right")
    order = release(client, "P-R1", ["R1C1"]).json()

    # a correction that leaves R1C1 unchanged keeps the card provable
    r = client.put("/papers/P-R1/matrices",
                   json={"front_matrix": [["101", "102"], ["103", "104"]],
                         "back_matrix": [["102", "101"], ["999", "104"]]})
    assert r.status_code == 200
    assert _retractions(client, "P-R1") == []

    # a correction to R1C1 itself makes the out card unprovable
    r = client.put("/papers/P-R1/matrices",
                   json={"front_matrix": [["777", "102"], ["103", "104"]],
                         "back_matrix": [["102", "777"], ["999", "104"]]})
    assert r.status_code == 200
    rets = _retractions(client, "P-R1")
    assert len(rets) == 1
    assert rets[0]["original_order_no"] == order["order_no"]
    assert rets[0]["cell"] == "R1C1"
    assert rets[0]["status"] == "outstanding"
    assert rets[0]["origin_numbers"] == ["101", "101"]


def test_flip_correction_marks_card_for_retraction(client):
    make_paper(client, "P-F1", FRONT, BACK_LR, "left_right")
    order = release(client, "P-F1", ["R1C1"]).json()
    assert _retractions(client, "P-F1") == []
    r = client.put("/papers/P-F1/flip", json={"flip": "top_bottom"})
    assert r.status_code == 200
    rets = _retractions(client, "P-F1")
    assert len(rets) == 1
    assert rets[0]["original_order_no"] == order["order_no"]
    assert rets[0]["cell"] == "R1C1"


def test_revert_does_not_close_retraction(client):
    make_paper(client, "P-REV", FRONT, BACK_LR, "left_right")
    release(client, "P-REV", ["R1C1"])
    client.put("/papers/P-REV/matrices",
               json={"front_matrix": [["777", "102"], ["103", "104"]],
                     "back_matrix": [["102", "777"], ["104", "103"]]})
    assert len(_retractions(client, "P-REV")) == 1
    # revert everything -> still on the retraction list
    client.put("/papers/P-REV/matrices",
               json={"front_matrix": FRONT, "back_matrix": BACK_LR})
    rets = _retractions(client, "P-REV")
    assert len(rets) == 1
    assert rets[0]["status"] == "outstanding"


def test_destruction_requires_matching_order_and_cell(client):
    make_paper(client, "P-D1", FRONT, BACK_LR, "left_right")
    order = release(client, "P-D1", ["R1C1"]).json()
    other = release(client, "P-D1", ["R1C2"]).json()

    # not yet retracted: destruction is still confirmable (card is out)
    bad = client.post("/papers/P-D1/destructions",
                      json={"original_order_no": "SO-999", "original_cell": "R1C1"})
    assert bad.status_code == 404
    bad = client.post("/papers/P-D1/destructions",
                      json={"original_order_no": order["order_no"],
                            "original_cell": "R2C2"})
    assert bad.status_code == 422

    ok = client.post("/papers/P-D1/destructions",
                     json={"original_order_no": order["order_no"],
                           "original_cell": "R1C1"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["serial"] == order["cards"][0]["serial"]
    assert body["original_order_no"] == order["order_no"]
    assert body["original_cell"] == "R1C1"

    # the cell can now be released again
    st = status(client, "P-D1")
    assert "R1C1" in st["releasable_cells"]
    # but the other card is untouched
    assert "R1C2" not in st["releasable_cells"]
    assert other["cards"][0]["serial"] != body["serial"]


def test_double_destruction_rejected(client):
    make_paper(client, "P-D2", FRONT, BACK_LR, "left_right")
    order = release(client, "P-D2", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}
    assert client.post("/papers/P-D2/destructions", json=payload).status_code == 200
    second = client.post("/papers/P-D2/destructions", json=payload)
    assert second.status_code == 409
    assert second.json()["detail"]["error"] == "already_destroyed"


def test_destruction_closes_retraction(client):
    make_paper(client, "P-D3", FRONT, BACK_LR, "left_right")
    order = release(client, "P-D3", ["R1C1"]).json()
    client.put("/papers/P-D3/matrices",
               json={"front_matrix": [["777", "102"], ["103", "104"]],
                     "back_matrix": [["102", "777"], ["104", "103"]]})
    assert len(_retractions(client, "P-D3")) == 1
    resp = client.post("/papers/P-D3/destructions",
                       json={"original_order_no": order["order_no"],
                             "original_cell": "R1C1"})
    assert resp.status_code == 200
    assert resp.json()["retraction_closed"] is True
    st = status(client, "P-D3")
    assert st["retractions"] == []
    assert len(st["resolved_retractions"]) == 1


def test_reprint_requires_destruction(client):
    make_paper(client, "P-RP1", FRONT, BACK_LR, "left_right")
    order = release(client, "P-RP1", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}
    blocked = client.post("/papers/P-RP1/reprints", json=payload)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["error"] == "destruction_not_confirmed"

    assert client.post("/papers/P-RP1/destructions", json=payload).status_code == 200
    ok = client.post("/papers/P-RP1/reprints", json=payload)
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["original_serial"] == order["cards"][0]["serial"]
    assert body["destroyed_order"] == order["order_no"]
    assert body["destroyed_cell"] == "R1C1"
    assert body["order"]["cells"] == ["R1C1"]
    assert body["order"]["numbers"] == ["101"]
    assert body["order"]["order_no"].startswith("RP-")
    assert body["replacement_serial"] != body["original_serial"]

    again = client.post("/papers/P-RP1/reprints", json=payload)
    assert again.status_code == 409
    assert again.json()["detail"]["error"] == "reprint_already_released"


def _mirror_lr(front):
    return [list(reversed(row)) for row in front]


def test_reprint_blocked_while_same_number_elsewhere_is_out(client):
    # R1C1=101 and R2C1=777 are released; then a correction makes R1C1=777 and
    # retracts the old R1C1 card (physical 101) while the R2C1 card (physical
    # 777) is still out.  Reprinting R1C1 at 777 must be blocked.
    front = [["101", "102"], ["777", "104"]]
    make_paper(client, "P-RP2", front, _mirror_lr(front), "left_right")
    first = release(client, "P-RP2", ["R1C1"]).json()
    second = release(client, "P-RP2", ["R2C1"]).json()
    assert second["numbers"] == ["777"]
    corrected = [["777", "102"], ["777", "104"]]
    client.put("/papers/P-RP2/matrices",
               json={"front_matrix": corrected, "back_matrix": _mirror_lr(corrected)})
    rets = _retractions(client, "P-RP2")
    assert {r["cell"] for r in rets} == {"R1C1"}
    payload = {"original_order_no": first["order_no"], "original_cell": "R1C1"}
    assert client.post("/papers/P-RP2/destructions", json=payload).status_code == 200
    blocked = client.post("/papers/P-RP2/reprints", json=payload)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["error"] == "same_number_card_still_out"
    assert blocked.json()["detail"]["original_order_no"] == second["order_no"]


def test_reprint_blocked_if_correction_made_cell_not_releasable(client):
    make_paper(client, "P-RP3", FRONT, BACK_LR, "left_right")
    order = release(client, "P-RP3", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}
    client.put("/papers/P-RP3/flip", json={"flip": "top_bottom"})  # retracts card
    assert client.post("/papers/P-RP3/destructions", json=payload).status_code == 200
    blocked = client.post("/papers/P-RP3/reprints", json=payload)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["error"] == "cell_not_releasable"


def test_only_the_changed_cell_is_retracted(client):
    make_paper(client, "P-RP4", FRONT, BACK_LR, "left_right")
    order = release(client, "P-RP4", ["R1C1", "R1C2"]).json()
    # an unrelated correction (row 2, where nothing was released) leaves both
    # released cards provable
    client.put("/papers/P-RP4/matrices",
               json={"front_matrix": [["101", "102"], ["103", "999"]],
                     "back_matrix": [["102", "101"], ["999", "103"]]})
    assert _retractions(client, "P-RP4") == []
    # now change only R1C1's numbers
    client.put("/papers/P-RP4/matrices",
               json={"front_matrix": [["777", "102"], ["103", "999"]],
                     "back_matrix": [["102", "777"], ["999", "103"]]})
    rets = _retractions(client, "P-RP4")
    assert {r["cell"] for r in rets} == {"R1C1"}
    assert client.post(
        "/papers/P-RP4/destructions",
        json={"original_order_no": order["order_no"], "original_cell": "R1C1"},
    ).status_code == 200
    # R1C2 was never destroyed; its card still blocks a reprint at that cell
    blocked = client.post(
        "/papers/P-RP4/reprints",
        json={"original_order_no": order["order_no"], "original_cell": "R1C2"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["error"] == "destruction_not_confirmed"


def test_reprint_card_blocks_further_release_at_same_cell(client):
    make_paper(client, "P-RP5", FRONT, BACK_LR, "left_right")
    order = release(client, "P-RP5", ["R1C1"]).json()
    payload = {"original_order_no": order["order_no"], "original_cell": "R1C1"}
    assert client.post("/papers/P-RP5/destructions", json=payload).status_code == 200
    reprint = client.post("/papers/P-RP5/reprints", json=payload).json()
    assert reprint["replacement_serial"] != order["cards"][0]["serial"]

    st = status(client, "P-RP5")
    cell = next(c for c in st["cells"] if c["cell"] == "R1C1")
    assert cell["can_release"] is False
    assert "same_number_card_out" in cell["blockers"]

    blocked = release(client, "P-RP5", ["R1C1"])
    assert blocked.status_code == 409
    blocker = blocked.json()["detail"]["blockers"][0]
    assert blocker["original_order_no"] == reprint["order"]["order_no"]
    assert blocker["serial"] == reprint["replacement_serial"]

    # destroying the reprint frees the cell again
    assert client.post(
        "/papers/P-RP5/destructions",
        json={"original_order_no": reprint["order"]["order_no"], "original_cell": "R1C1"},
    ).status_code == 200
    assert "R1C1" in status(client, "P-RP5")["releasable_cells"]


def test_undecided_flip_choice_does_not_retract_both_flips_cell(client):
    matrix = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]]
    make_paper(client, "P-UD1", matrix, matrix, "undecided")
    order = release(client, "P-UD1", ["R2C2"]).json()
    assert order["numbers"] == ["5"]
    # deciding either flip keeps the released card provable at the centre
    for flip in ("left_right", "top_bottom"):
        assert client.put("/papers/P-UD1/flip", json={"flip": flip}).status_code == 200
        assert _retractions(client, "P-UD1") == []
    st = status(client, "P-UD1")
    # under the final top_bottom flip only the middle row lines up; the cell
    # already released stays held because its card is still out
    assert st["releasable_cells"] == ["R2C1", "R2C3"]
    assert st["flip"] == "top_bottom"


def test_serial_numbers_are_unique_and_can_be_supplied(client):
    make_paper(client, "P-SN", FRONT, BACK_LR, "left_right")
    a = release(client, "P-SN", ["R1C1", "R1C2"]).json()
    b = release(client, "P-SN", ["R2C1"], serials={"R2C1": "CARD-9"}).json()
    assert b["cards"][0]["serial"] == "CARD-9"
    serials = {c["serial"] for c in a["cards"]} | {c["serial"] for c in b["cards"]}
    assert len(serials) == 3
    dup = release(client, "P-SN", ["R2C2"], serials={"R2C2": "CARD-9"})
    assert dup.status_code == 409
    assert any(x["code"] == "serial_already_exists"
               for x in dup.json()["detail"]["blockers"])
    make_paper(client, "P-LST", FRONT, BACK_LR, "left_right")
    a = release(client, "P-LST", ["R1C1"]).json()
    b = release(client, "P-LST", ["R1C2"]).json()
    client.put("/papers/P-LST/matrices",
               json={"front_matrix": [["888", "999"], ["103", "104"]],
                     "back_matrix": [["888", "999"], ["104", "103"]]})
    st = status(client, "P-LST")
    found = {(r["original_order_no"], r["cell"]) for r in st["retractions"]}
    assert found == {(a["order_no"], "R1C1"), (b["order_no"], "R1C2")}
    # row 1 is now different on both faces -> held; row 2 still matches
    assert st["releasable_cells"] == ["R2C1", "R2C2"]
