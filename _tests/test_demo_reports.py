"""Demo report pages: ``/report.html?demo=...`` backed by static JSON."""
from __future__ import annotations


def test_demo_report_html_served(client):
    r = client.get("/report.html")
    assert r.status_code == 200, r.text
    assert "<html" in r.text.lower()


def test_demo_gc_json_served(client):
    r = client.get("/demo/gc.json")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stats"]["collector"] == "CMS"
    assert body["ai_conclusion"]


def test_demo_jstack_json_served(client):
    r = client.get("/demo/jstack.json")
    assert r.status_code == 200, r.text
    assert r.json()["stats"]["total_threads"] > 0
