from fastapi.testclient import TestClient

from app.main import create_app


def test_demo_page_is_served_with_its_scenarios():
    with TestClient(create_app()) as c:
        r = c.get("/demo/")
        assert r.status_code == 200
        assert "Gathr demo console" in r.text
        for scenario in (
            "auth-tamper",
            "con-race",
            "contract-problem",
            "dom-waitlist",
            "off-promote",
            "off-foreign",
            "off-idem",
            "ops-cancel-ws",
            "ops-filter",
            "ops-ratelimit",
            "off-window",
            "ops-subscription",
        ):
            assert scenario in r.text
        for control in ("wOffer", "mySub", "doSub"):  # offer window and subscription controls
            assert control in r.text


def test_root_redirects_to_the_demo():
    with TestClient(create_app()) as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code in (302, 307)
        assert r.headers["location"] == "/demo/"


def test_saved_evidence_is_served():
    with TestClient(create_app()) as c:
        r = c.get("/demo/evidence/concurrency_protected.txt")
        assert r.status_code == 200 and "PROTECTED" in r.text


def test_contract_diff_evidence_is_served():
    with TestClient(create_app()) as c:
        r = c.get("/demo/evidence/contract_diff.txt")
        assert r.status_code == 200 and "0 breaking change(s)" in r.text


def test_demo_routes_are_not_part_of_the_api_contract():
    with TestClient(create_app()) as c:
        paths = c.get("/api/openapi.json").json()["paths"]
        assert not any(p.startswith("/demo") for p in paths)
