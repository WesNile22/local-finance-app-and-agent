"""Web server protections: cross-site requests, security headers, upload size cap, local-model guard.

Runs on demo data only (FINANCE_DEMO=1), so it never opens a real database.

    python evals/test_server.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FINANCE_DEMO"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

import agent  # noqa: E402
import calc  # noqa: E402
import importer  # noqa: E402
import server  # noqa: E402

client = TestClient(server.app, base_url="http://localhost")


def test_runs_on_demo_data_only():
    assert server.IS_DEMO and server.DB_PATH == server.DEMO_DB


def test_same_origin_and_scripts_are_allowed():
    assert client.get("/api/summary").status_code == 200                       # curl, tests: no browser headers
    assert client.get("/api/summary", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.get("/api/summary", headers={"Sec-Fetch-Site": "none"}).status_code == 200  # typed in the address bar
    r = client.post("/api/what-if", headers={"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
                    json={"overrides": [{"target": "expense", "target_name": "Childcare", "op": "remove"}]})
    assert r.status_code == 200


def test_other_websites_are_refused():
    for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        assert client.get("/api/summary", headers=headers).status_code == 403
        assert client.get("/api/export/backup", headers=headers).status_code == 403
    # Older browsers without Sec-Fetch-*: a write from a foreign Origin is refused.
    r = client.post("/api/reset-demo", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/import/parse?filename=a.csv", headers={"Origin": "http://localhost.evil.example"},
                    content=b"Date,Description,Amount\n")
    assert r.status_code == 403


def test_dns_rebinding_host_is_refused():
    assert client.get("/api/summary", headers={"Host": "attacker.example"}).status_code == 400


def test_security_headers_on_pages_and_api():
    for path in ("/", "/api/summary"):
        h = client.get(path).headers
        assert "frame-ancestors 'none'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "no-referrer"
    assert "content-security-policy" in client.get("/api/summary", headers={"Sec-Fetch-Site": "cross-site"}).headers


def test_upload_cap_holds_without_content_length():
    big = b"x" * (importer.MAX_BYTES + 1)

    def chunks():  # a chunked body: no Content-Length header to trust
        for i in range(0, len(big), 1 << 20):
            yield big[i:i + (1 << 20)]

    r = client.post("/api/import/parse?filename=a.csv", content=chunks())
    assert r.status_code == 400 and "10 MB" in r.json()["detail"]
    r = client.post("/api/import/parse?filename=a.csv", content=b"x", headers={"Content-Length": str(importer.MAX_BYTES + 1)})
    assert r.status_code in (400, 413)


def test_terminal_agent_refuses_a_remote_model():
    old = os.environ.pop("ALLOW_REMOTE_LLM", None)
    try:
        for url in ("https://api.example.com/v1", "http://192.168.1.20:1234/v1"):
            try:
                agent.chat([{"role": "user", "content": "hi"}], base_url=url)
                assert False, url
            except calc.FinanceError as e:
                assert "not this computer" in str(e)
        agent.assert_local_model("http://127.0.0.1:1234/v1")
        agent.assert_local_model("http://localhost:11434/v1")
    finally:
        if old is not None:
            os.environ["ALLOW_REMOTE_LLM"] = old


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
