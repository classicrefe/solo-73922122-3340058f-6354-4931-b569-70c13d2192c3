from tests.conftest import make_paper, release, status


FRONT = [["101", "102"], ["103", "104"]]
BACK_LR = [["102", "101"], ["104", "103"]]   # matches FRONT under left_right
BACK_TB = [["103", "104"], ["101", "102"]]   # matches FRONT under top_bottom
BACK_LR_PART = [["102", "101"], ["103", "104"]]  # row 2 wrong under left_right


def test_undecided_flip_only_centre_cell_of_odd_matrix_passes(client):
    matrix = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]]
    make_paper(client, "P-UND", matrix, matrix, "undecided")
    st = status(client, "P-UND")
    # A cell passes with an undecided flip only if both flips map the back onto
    # the same number; for this matrix that is the centre cell only.
    assert st["releasable_cells"] == ["R2C2"]
    centre = next(c for c in st["cells"] if c["cell"] == "R2C2")
    assert centre["back"] == ["5", "5"]
    assert centre["front_back_match"] is True
    blocked = next(c for c in st["cells"] if c["cell"] == "R1C1")
    assert blocked["back"] == ["3", "7"]
    assert blocked["front_back_match"] is False


def test_undecided_flip_uniform_matrix_passes_everywhere(client):
    matrix = [["7", "7"], ["7", "7"]]
    make_paper(client, "P-UNI", matrix, matrix, "undecided")
    st = status(client, "P-UNI")
    assert st["releasable_cells"] == ["R1C1", "R1C2", "R2C1", "R2C2"]
    assert release(client, "P-UNI", ["R1C1"]).status_code == 201
    # now a same-number card is out, so the other cells are held
    st = status(client, "P-UNI")
    assert st["releasable_cells"] == []
    assert all("same_number_card_out" in c["blockers"] for c in st["cells"])
    assert release(client, "P-UNI", ["R1C2"]).status_code == 409


def test_decided_flip_releases_matching_cells(client):
    make_paper(client, "P-LR", FRONT, BACK_LR, "left_right")
    st = status(client, "P-LR")
    assert st["releasable_cells"] == ["R1C1", "R1C2", "R2C1", "R2C2"]
    assert st["cells"][0]["back"] == "101"

    make_paper(client, "P-TB", FRONT, BACK_TB, "top_bottom")
    st = status(client, "P-TB")
    assert st["releasable_cells"] == ["R1C1", "R1C2", "R2C1", "R2C2"]

    # the wrong flip blocks everything
    make_paper(client, "P-WRONG", FRONT, BACK_TB, "left_right")
    assert status(client, "P-WRONG")["releasable_cells"] == []


def test_partial_matrix_blocks_only_mismatched_cells(client):
    make_paper(client, "P-PART", FRONT, BACK_LR_PART, "left_right")
    st = status(client, "P-PART")
    assert st["releasable_cells"] == ["R1C1", "R1C2"]
    blocked = {c["cell"] for c in st["cells"] if not c["front_back_match"]}
    assert blocked == {"R2C1", "R2C2"}


def test_release_returns_order_number_and_cards(client):
    make_paper(client, "P-OK", FRONT, BACK_LR, "left_right")
    resp = release(client, "P-OK", ["R1C1", "R1C2"])
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "released"
    assert body["order_no"].startswith("SO-")
    assert body["cells"] == ["R1C1", "R1C2"]
    assert body["numbers"] == ["101", "102"]
    assert len(body["cards"]) == 2
    assert all(c["status"] == "out" for c in body["cards"])
    assert len({c["serial"] for c in body["cards"]}) == 2


def test_one_bad_cell_returns_whole_order(client):
    make_paper(client, "P-BAD", FRONT, [["102", "101"], ["999", "103"]], "left_right")
    resp = release(client, "P-BAD", ["R1C1", "R2C2"])
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["error"] == "order_returned"
    assert detail["order_no"].startswith("RJ-")
    assert detail["blockers"][0]["code"] == "front_back_mismatch"
    # nothing was issued
    st = status(client, "P-BAD")
    assert st["releasable_cells"] == ["R1C1", "R1C2", "R2C1"]


def test_duplicate_number_inside_order_returns_it(client):
    matrix = [["1", "1"], ["3", "4"]]
    make_paper(client, "P-DUP", matrix, matrix, "left_right")
    resp = release(client, "P-DUP", ["R1C1", "R1C2"])
    assert resp.status_code == 409
    codes = {b["code"] for b in resp.json()["detail"]["blockers"]}
    assert "duplicate_number_in_order" in codes


def test_same_number_card_out_returns_order(client):
    make_paper(client, "P-RETRY", FRONT, BACK_LR, "left_right")
    first = release(client, "P-RETRY", ["R1C1"])
    assert first.status_code == 201, first.text
    st = status(client, "P-RETRY")
    assert "R1C1" not in st["releasable_cells"]
    cell = next(c for c in st["cells"] if c["cell"] == "R1C1")
    assert "same_number_card_out" in cell["blockers"]
    second = release(client, "P-RETRY", ["R1C1", "R1C2"])
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert any(b["code"] == "card_still_out" for b in detail["blockers"])
    assert any(b.get("original_order_no") == first.json()["order_no"]
               for b in detail["blockers"])


def test_duplicate_cell_in_request_returns_order(client):
    make_paper(client, "P-DC", FRONT, BACK_LR, "left_right")
    resp = release(client, "P-DC", ["R1C1", "R1C1"])
    assert resp.status_code == 409
    assert any(b["code"] == "duplicate_cell"
               for b in resp.json()["detail"]["blockers"])


def test_out_of_range_cell_returns_order(client):
    make_paper(client, "P-OOR", FRONT, BACK_LR, "left_right")
    resp = release(client, "P-OOR", ["R9C9"])
    assert resp.status_code == 409
    assert any(b["code"] == "invalid_cell"
               for b in resp.json()["detail"]["blockers"])


def test_matrix_validation(client):
    r = client.post("/papers", json={"paper_no": "P-X", "front_matrix": [["1"]],
                                     "back_matrix": [["1", "2"]], "flip": "undecided"})
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "shape_mismatch"
    r = client.post("/papers", json={"paper_no": "P-Y", "front_matrix": [["1"], ["2", "3"]],
                                     "back_matrix": [["1"], ["2"]], "flip": "undecided"})
    assert r.status_code == 422
    r = client.post("/papers", json={"paper_no": "P-Z", "front_matrix": [[""]],
                                     "back_matrix": [[""]], "flip": "undecided"})
    assert r.status_code == 422
    r = client.post("/papers", json={"paper_no": "P-Z", "front_matrix": [["1"]],
                                     "back_matrix": [["1"]], "flip": "diagonal"})
    assert r.status_code == 422
