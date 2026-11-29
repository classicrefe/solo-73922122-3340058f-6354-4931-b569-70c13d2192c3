import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / f"cards-{uuid.uuid4().hex}.db"
    monkeypatch.setenv("CARD_DB_PATH", str(db_file))
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def make_paper(client, paper_no="P-1", front=None, back=None, flip="undecided"):
    front = front or [["101", "102"], ["103", "104"]]
    back = back or [["101", "102"], ["103", "104"]]
    resp = client.post(
        "/papers",
        json={"paper_no": paper_no, "front_matrix": front,
              "back_matrix": back, "flip": flip},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def release(client, paper_no, cells, serials=None):
    payload = {"cells": cells}
    if serials is not None:
        payload["serials"] = serials
    return client.post(f"/papers/{paper_no}/orders", json=payload)


def status(client, paper_no):
    resp = client.get(f"/papers/{paper_no}/status")
    assert resp.status_code == 200, resp.text
    return resp.json()
