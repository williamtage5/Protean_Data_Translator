import shutil
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from data_translator.storage import write_json
from data_translator.ui_server import create_app


def _make_test_project(tmp_path):
    project = Path(__file__).resolve().parents[1]
    for folder in (".agents", "examples", "converters"):
        shutil.copytree(project / folder, tmp_path / folder)
    batch = tmp_path / "inbox/pending/sample_batch"
    (batch / "input").mkdir(parents=True)
    (batch / "output").mkdir(parents=True)
    (batch / "需求.md").write_text("测试批次需求", encoding="utf-8")
    write_json(batch / "input/a.json", {"k": "1"})
    write_json(batch / "output/b.json", {"id": 1})
    write_json(batch / "pairs.json", [{"input": {"k": "1"}, "output": {"id": 1}}])
    return tmp_path


def test_ui_rest_endpoints_auth_overview_inspector_and_dry_run(tmp_path):
    root = _make_test_project(tmp_path)
    app = create_app(root=root, token="test-secret-token")
    headers = {"X-UI-Token": "test-secret-token"}

    with TestClient(app) as client:
        # Index page & offline vendor assets
        page = client.get("/")
        assert page.status_code == 200
        assert "test-secret-token" in page.text
        assert client.get("/static/vendor/xterm.js").status_code == 200
        assert client.get("/static/vendor/xterm.css").status_code == 200
        assert client.get("/static/vendor/xterm-addon-fit.js").status_code == 200

        # Auth guard
        assert client.get("/api/overview").status_code == 403

        # Overview scans inbox/pending, examples, converters
        ov = client.get("/api/overview", headers=headers)
        assert ov.status_code == 200
        data = ov.json()
        assert data["pending_batches"][0]["name"] == "sample_batch"
        assert data["pending_batches"][0]["input_files"] == ["input/a.json"]
        assert data["pending_batches"][0]["output_files"] == ["output/b.json"]
        assert data["pending_batches"][0]["pairs_count"] == 1
        assert any(f["id"] == "demo.person.flat@1" for f in data["formats"])
        assert any(c["name"] == "person_flat_to_nested" for c in data["converters"])

        # Format schema & samples detail
        fmt = client.get("/api/format/demo.person.flat@1", headers=headers)
        assert fmt.status_code == 200
        assert "person_id" in fmt.json()["schema"]["fields"]

        # Converter source detail
        conv = client.get("/api/converter/person_flat_to_nested/v1", headers=headers)
        assert conv.status_code == 200
        assert "def convert" in conv.json()["code"]

        # Strict zero-AI dry-run
        dr = client.post(
            "/api/dry-run",
            headers=headers,
            json={
                "source": "demo.person.flat@1",
                "target": "demo.person.nested@1",
                "rule": "default",
                "records": {"person_id": "42", "name": "Lin", "postal_code": "00123"},
            },
        )
        assert dr.status_code == 200
        assert dr.json()["emitted_count"] == 1
        assert dr.json()["outputs"] == [{"id": 42, "profile": {"name": "Lin", "postal_code": "00123"}}]


def test_ui_pty_websocket_real_bidirectional_interaction(tmp_path):
    root = _make_test_project(tmp_path)
    app = create_app(root=root, token="pty-token")
    headers = {"X-UI-Token": "pty-token"}

    with TestClient(app) as client:
        # Spawn a real interactive Python script inside ConPTY
        script = "import sys; print('READY_PTY', flush=True); line = input(); print('ECHO:' + line, flush=True)"
        info = app.state.pty.start(
            "intake",
            [sys.executable, "-u", "-c", script],
            cwd=root,
            label="pty-smoke",
            profile="test",
            engine="builtin",
        )
        assert info["running"] is True

        with client.websocket_connect("/ws/terminal/intake?token=pty-token") as ws:
            ws.send_text('{"type": "resize", "cols": 100, "rows": 30}')
            collected = ""
            deadline = time.monotonic() + 8
            sent = False
            while time.monotonic() < deadline:
                chunk = ws.receive_text()
                collected += chunk
                if "READY_PTY" in collected and not sent:
                    ws.send_text("hello-world\r")
                    sent = True
                if "ECHO:hello-world" in collected:
                    break
            assert "READY_PTY" in collected
            assert "ECHO:hello-world" in collected

        stop_resp = client.post("/api/session/intake/stop", headers=headers)
        assert stop_resp.status_code == 200
        assert stop_resp.json()["running"] is False
