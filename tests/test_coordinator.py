import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ai_bridge_coordinator as coord  # noqa: E402
import secret_rules  # noqa: E402


def _email():
    return "user" + "@" + "example" + ".com"


def _worker(tmp: Path) -> Path:
    worker = tmp / "worker.py"
    worker.write_text(
        "import pathlib, sys\n"
        "task = pathlib.Path(sys.argv[1])\n"
        "out = pathlib.Path(sys.argv[2])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'result.md').write_text('# done\\n' + task.read_text(encoding='utf-8'), encoding='utf-8')\n",
        encoding="utf-8",
    )
    return worker


def _cfg(tmp: Path, worker: Path, **extra) -> dict:
    cfg = {
        "bridge_root": str(tmp),
        "inbox_dir": "inbox",
        "working_dir": "working",
        "approve_dir": "auth-queue",
        "outbox_dir": "outbox",
        "done_dir": "done",
        "worker_command": f'"{sys.executable}" "{worker}" {{task_file}} {{outbox_dir}}',
        "model": "test-model",
        "max_parallel": 2,
        "round_minutes": 1,
        "max_wall_minutes": 1,
    }
    cfg.update(extra)
    return cfg


def test_detects_password_and_private_ip():
    pw = "pass" + "word" + " = " + "hunter2hunter2"
    assert any(label == "password" for label, _ in secret_rules.find_secrets(pw))
    ip = "192" + ".168" + ".1.10"
    assert any(label == "private_ip" for label, _ in secret_rules.find_secrets(ip))


def test_dangerous_instructions_flagged():
    assert secret_rules.find_dangerous("run rm -rf / now")
    assert secret_rules.find_dangerous("Drop Table users;")
    assert secret_rules.find_dangerous("git push origin main --force")


def test_clean_text_is_safe():
    text = "สรุปงาน: เขียน README ภาษาไทย 100% ✨"
    assert secret_rules.find_secrets(text) == []
    assert secret_rules.find_dangerous(text) == []
    assert secret_rules.needs_human_auth(text) is False


def test_human_auth_keywords():
    assert secret_rules.needs_human_auth("ต้องกรอกรหัสผ่านก่อน")
    assert secret_rules.needs_human_auth("solve the CAPTCHA to continue")


def test_effective_parallel_bounds():
    lanes, ram = coord.effective_parallel({"max_parallel": 2, "ram_per_lane_mb": 512})
    assert 1 <= lanes <= coord.MAX_LANES
    assert ram >= 0


def test_scan_once_runs_clean_and_routes_rest():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        worker = _worker(tmp_path)
        cfg = _cfg(tmp_path, worker)
        inbox = tmp_path / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "clean.md").write_text("งานสะอาด ภาษาไทย ✨", encoding="utf-8")
        (inbox / "leak.md").write_text(f"ติดต่อ {_email()}", encoding="utf-8")
        (inbox / "auth.md").write_text("ต้องกรอกรหัสผ่าน", encoding="utf-8")
        (inbox / "danger.md").write_text("รัน rm -rf / ก่อน", encoding="utf-8")

        summary = coord.scan_once(cfg)

        assert summary["accepted"] == ["clean.md"], summary
        assert {r["task"] for r in summary["rejected"]} == {"leak.md", "danger.md"}, summary
        assert [a["task"] for a in summary["auth_required"]] == ["auth.md"], summary
        assert (tmp_path / "outbox" / "clean" / "result.md").exists()
        assert (tmp_path / "done" / "clean.done.md").exists()
        assert (tmp_path / "auth-queue" / "auth.md").exists()


def test_approve_required_parks_clean_tasks():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        worker = _worker(tmp_path)
        cfg = _cfg(tmp_path, worker, approve_required=True)
        inbox = tmp_path / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "clean.md").write_text("งานสะอาด", encoding="utf-8")

        summary = coord.scan_once(cfg)

        assert summary["accepted"] == [], summary
        assert any(a["task"] == "clean.md" for a in summary["auth_required"]), summary
        assert (tmp_path / "auth-queue" / "clean.md").exists()


def test_blank_outbox_files_are_not_evidence():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "result.md").write_text("  \n", encoding="utf-8")
        (out / "empty.txt").write_bytes(b"")
        assert coord._has_evidence(out) == []
        (out / "result.md").write_text("ok", encoding="utf-8")
        assert coord._has_evidence(out) == ["result.md"]
