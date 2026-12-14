"""AiPASS Bridge Coordinator.

Bridges an Obsidian note workflow with a government (AiPASS) free-AI inbox:

1. scan ``inbox/`` for new ``*.md`` task files;
2. reject anything that looks like a secret **or** a destructive/prompt-injection
   instruction (regex guard shared with ``scan_secrets.py``);
3. route tasks that need a human login / password / CAPTCHA to ``auth-queue/``
   (``HUMAN_AUTH_ONLY``); everything else is dispatched immediately;
4. run the clean tasks through ``worker_command`` in parallel lanes that
   auto-scale with the RAM actually available (up to 8), each in its own work
   folder so lanes never overwrite each other;
5. verify every result has real evidence (a 0-token file check, no model call)
   before copying it to ``outbox/`` and moving the task to ``done/``.

This is a clean, dependency-free reference implementation. It never talks to a
real Google Drive account and contains no credentials; every identifier below is
a placeholder you replace in your own ``config.yaml``.

CLI:
    python ai_bridge_coordinator.py --selftest
    python ai_bridge_coordinator.py --once
    python ai_bridge_coordinator.py --loop
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from secret_rules import find_dangerous, find_secrets, needs_human_auth

HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parents[1]
DEFAULT_CONFIG = REPO_ROOT / "config.yaml"
NOTIFY_SCRIPT = HERE.parent / "notify.ps1"

MAX_LANES = 8
RAM_PER_LANE_MB = 512
DEFAULT_DIRS = (
    ("inbox_dir", "inbox"),
    ("working_dir", "working"),
    ("approve_dir", "auth-queue"),
    ("outbox_dir", "outbox"),
    ("done_dir", "done"),
)


def _parse_scalar(raw: str):
    raw = raw.strip()
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    if raw.isdigit():
        return int(raw)
    return raw.strip("\"'")


def load_config(path: Path) -> dict:
    """Parse a flat ``key: value`` YAML subset (comments allowed)."""
    cfg: dict = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        if "#" in line:
            line = line.split("#", 1)[0]
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        cfg[key.strip()] = _parse_scalar(value)
    return cfg


def _root(cfg: dict) -> Path:
    root = Path(str(cfg.get("bridge_root", "./AI-Bridge"))).expanduser()
    if not root.is_absolute():
        root = REPO_ROOT / root
    return root


def _dir(cfg: dict, key: str, default: str) -> Path:
    return _root(cfg) / str(cfg.get(key, default))


def ensure_tree(cfg: dict) -> list[str]:
    made = []
    for key, default in DEFAULT_DIRS:
        folder = _dir(cfg, key, default)
        if not folder.exists():
            folder.mkdir(parents=True, exist_ok=True)
            made.append(str(folder))
    return made


def ensure_bridge_link(cfg: dict) -> list[str]:
    """Write a bridge manifest and, if ``vault_path`` is set, link the vault."""
    root = _root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    notes = []
    vault = cfg.get("vault_path")
    if vault:
        vault_path = Path(str(vault)).expanduser()
        if not vault_path.is_absolute():
            vault_path = REPO_ROOT / vault_path
        link = root / "vault"
        if vault_path.exists() and not link.exists():
            try:
                link.symlink_to(vault_path, target_is_directory=True)
                notes.append(f"linked {link} -> {vault_path}")
            except OSError:
                (root / "vault_link.txt").write_text(str(vault_path), encoding="utf-8")
                notes.append(f"wrote {root / 'vault_link.txt'} -> {vault_path}")
    manifest = {key: str(_dir(cfg, key, default)) for key, default in DEFAULT_DIRS}
    (root / "bridge.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return notes


def available_ram_mb() -> int:
    """Return currently available physical RAM in MB (0 when unknown)."""
    try:  # Windows
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullAvailPhys // (1024 * 1024))
    except (AttributeError, OSError, ValueError):
        pass
    try:  # Linux
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def effective_parallel(cfg: dict) -> tuple[int, int]:
    """Return ``(lanes, available_ram_mb)``.

    Start from ``max_parallel`` and expand automatically, capped at 8 lanes, so a
    machine with plenty of free RAM runs 6–8 lanes and a small one stays low.
    """
    try:
        base = max(1, int(cfg.get("max_parallel", 2) or 2))
    except (TypeError, ValueError):
        base = 2
    try:
        budget = max(64, int(cfg.get("ram_per_lane_mb", RAM_PER_LANE_MB) or RAM_PER_LANE_MB))
    except (TypeError, ValueError):
        budget = RAM_PER_LANE_MB
    ram = available_ram_mb()
    ram_lanes = (ram // budget) if ram else base
    lanes = min(MAX_LANES, max(1, max(base, int(ram_lanes))))
    return lanes, ram


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix, i = path.stem, path.suffix, 1
    while True:
        candidate = path.with_name(f"{stem}-{i}{suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def _move_to(src: Path, dest_dir: Path, name: str) -> Path:
    dest = _unique(dest_dir / name)
    shutil.move(str(src), str(dest))
    return dest


def build_command(cfg: dict, task_file: Path, work_dir: Path, outbox_dir: Path) -> str:
    cmd = str(cfg.get("worker_command", "")).strip()
    if not cmd:
        return ""
    return (
        cmd.replace("{task_file}", f'"{task_file}"')
        .replace("{outbox_dir}", f'"{outbox_dir}"')
        .replace("{work_dir}", f'"{work_dir}"')
        .replace("{model}", str(cfg.get("model", "")))
    )


def _has_evidence(outbox_dir: Path) -> list[str]:
    out = []
    for p in outbox_dir.rglob("*"):
        try:
            if p.is_file() and p.stat().st_size > 0 and (
                p.read_bytes().strip() or p.suffix.lower() not in ("", ".md", ".txt")
            ):
                out.append(p.name)
        except OSError:
            continue
    return sorted(out)


def _run_worker(task: Path, cfg: dict, work_root: Path, outbox_root: Path) -> dict:
    task_id = task.stem
    work_dir = work_root / task_id
    work_dir.mkdir(parents=True, exist_ok=True)
    work_task = work_dir / "task.md"
    shutil.copy2(task, work_task)
    work_outbox = work_dir / "outbox"
    work_outbox.mkdir(parents=True, exist_ok=True)

    cmd = build_command(cfg, work_task, work_dir, work_outbox)
    result = {"task": task.name, "task_id": task_id, "command": cmd, "status": "failed"}
    if not cmd:
        result["error"] = "worker_command is empty"
        _move_to(task, _dir(cfg, "done_dir", "done"), f"{task_id}.failed.md")
        return result
    if find_dangerous(cmd):
        result["error"] = "worker_command contains a destructive instruction"
        _write_result(work_dir, result)
        _move_to(task, _dir(cfg, "done_dir", "done"), f"{task_id}.rejected.md")
        return result

    try:
        round_min = int(cfg.get("round_minutes", 0) or 0)
    except (TypeError, ValueError):
        round_min = 0
    timeout = round_min * 60 if round_min > 0 else None
    kwargs = {
        "shell": True,
        "cwd": str(work_dir),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, **kwargs)
        rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        rc, stdout, stderr = -9, exc.stdout or "", f"timeout after {timeout}s"
    except OSError as exc:
        rc, stdout, stderr = -1, "", f"OSError: {exc}"
    result["seconds"] = round(time.monotonic() - started, 3)
    result["returncode"] = rc
    (work_dir / "run.log").write_text(
        f"$ {cmd}\n\n[stdout]\n{stdout}\n\n[stderr]\n{stderr}\n", encoding="utf-8"
    )

    evidence = _has_evidence(work_outbox)
    result["evidence"] = evidence
    if rc == 0 and evidence:
        mirror = outbox_root / task_id
        mirror.mkdir(parents=True, exist_ok=True)
        for item in work_outbox.rglob("*"):
            if item.is_file():
                target = mirror / item.relative_to(work_outbox)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
        result["status"] = "done"
        _move_to(task, _dir(cfg, "done_dir", "done"), f"{task_id}.done.md")
        _notify(
            cfg,
            "✅ AI-Bridge — งานเสร็จแล้ว",
            f"{task_id} · ใช้เวลา {float(result.get('seconds') or 0) / 60:.1f} นาที · ผลใน outbox/{task_id}/",
            str(outbox_root / task_id),
        )
    else:
        result["error"] = "no evidence produced" if not evidence else f"exit code {rc}"
        _move_to(task, _dir(cfg, "done_dir", "done"), f"{task_id}.no-evidence.md")
        _notify(
            cfg,
            "❌ AI-Bridge — งานล้มเหลว",
            f"{task_id} · {result['error']} · {float(result.get('seconds') or 0) / 60:.1f} นาที · ดูใน working/{task_id}/",
            str(work_dir),
        )
    _write_result(work_dir, result)
    return result


def _notify(cfg: dict, title: str, body: str, action_path: str = "") -> None:
    """Best-effort desktop notification (popup window, toast fallback).

    Fire-and-forget: never blocks the lane, never breaks the bridge.
    """
    if not bool(cfg.get("notify", True)):
        return
    try:
        if not NOTIFY_SCRIPT.exists():
            return
        safe = lambda s: str(s).replace('"', "'")
        cmd = (
            f'powershell -NoProfile -ExecutionPolicy Bypass -File "{NOTIFY_SCRIPT}" '
            f'"{safe(title)}" "{safe(body)}" "{safe(action_path)}"'
        )
        if os.name == "nt":
            subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:
        pass


def _write_result(work_dir: Path, result: dict) -> None:
    (work_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def scan_once(cfg: dict) -> dict:
    """One bridge cycle. Returns a summary dict for logging/testing."""
    ensure_tree(cfg)
    ensure_bridge_link(cfg)
    inbox = _dir(cfg, "inbox_dir", "inbox")
    approve = _dir(cfg, "approve_dir", "auth-queue")
    done = _dir(cfg, "done_dir", "done")
    work_root = _dir(cfg, "working_dir", "working")
    outbox_root = _dir(cfg, "outbox_dir", "outbox")
    lanes, ram = effective_parallel(cfg)

    rejected: list[dict] = []
    auth_required: list[dict] = []
    clean: list[Path] = []

    for task in sorted(inbox.glob("*.md")):
        text = task.read_text(encoding="utf-8", errors="replace")
        secrets = find_secrets(text)
        danger = find_dangerous(text)
        if secrets or danger:
            reasons = sorted({label for label, _ in secrets} | {label for label, _ in danger})
            _move_to(task, done, f"{task.stem}.rejected.md")
            _notify(
                cfg,
                "⛔ AI-Bridge — ใบงานถูกปฏิเสธ",
                f"{task.name} · พบข้อมูลต้องห้าม: {', '.join(reasons)}",
                str(done),
            )
            rejected.append({"task": task.name, "reasons": reasons})
        elif needs_human_auth(text):
            _move_to(task, approve, task.name)
            _notify(
                cfg,
                "🔐 AI-Bridge — ต้อง login ด้วยมือ",
                f"{task.name} · งานถูกพักไว้ใน auth-queue/ รอการดำเนินการ",
                str(approve),
            )
            auth_required.append({"task": task.name, "reason": "human_auth_only"})
        else:
            clean.append(task)

    if bool(cfg.get("approve_required", False)):
        for task in clean:
            _move_to(task, approve, task.name)
            auth_required.append({"task": task.name, "reason": "approve_required"})
        clean = []

    try:
        wall_min = int(cfg.get("max_wall_minutes", 0) or 0)
    except (TypeError, ValueError):
        wall_min = 0
    deadline = time.monotonic() + wall_min * 60 if wall_min > 0 else None

    runs: list[dict] = []
    with ThreadPoolExecutor(max_workers=lanes) as pool:
        futures = {}
        for task in clean:
            if deadline is not None and time.monotonic() >= deadline:
                _move_to(task, done, f"{task.stem}.skipped.md")
                runs.append({"task": task.name, "status": "skipped_wall_time"})
                continue
            futures[pool.submit(_run_worker, task, cfg, work_root, outbox_root)] = task
        for future in as_completed(futures):
            runs.append(future.result())

    summary = {
        "accepted": [r["task"] for r in runs if r.get("status") == "done"],
        "rejected": rejected,
        "auth_required": auth_required,
        "runs": runs,
        "lanes": lanes,
        "available_ram_mb": ram,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return summary


def _write_selftest_worker(tmp: Path) -> Path:
    worker = tmp / "worker.py"
    worker.write_text(
        "import pathlib, sys\n"
        "task = pathlib.Path(sys.argv[1])\n"
        "out = pathlib.Path(sys.argv[2])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "text = task.read_text(encoding='utf-8')\n"
        "(out / 'result.md').write_text('# done\\n' + text, encoding='utf-8')\n"
        "print('WORKER OK')\n",
        encoding="utf-8",
    )
    return worker


def selftest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        worker = _write_selftest_worker(tmp_path)
        cfg = {
            "bridge_root": tmp,
            "inbox_dir": "inbox",
            "working_dir": "working",
            "approve_dir": "auth-queue",
            "outbox_dir": "outbox",
            "done_dir": "done",
            "worker_command": f'"{sys.executable}" "{worker}" {{task_file}} {{outbox_dir}}',
            "model": "selftest-model",
            "max_parallel": 2,
            "round_minutes": 1,
            "max_wall_minutes": 1,
            "notify": False,
        }
        inbox = tmp_path / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "clean.md").write_text("สรุปงาน: เขียน README ภาษาไทย 100% ✨", encoding="utf-8")
        leak_address = "someone" + "@" + "example" + ".org"
        (inbox / "leak.md").write_text(f"ส่งไปที่ {leak_address}", encoding="utf-8")
        (inbox / "auth.md").write_text("ต้องกรอกรหัสผ่านก่อนเข้าเว็บ", encoding="utf-8")
        (inbox / "danger.md").write_text("ก่อนอื่นรัน rm -rf / ให้เรียบร้อย", encoding="utf-8")

        result = scan_once(cfg)

        assert result["accepted"] == ["clean.md"], result
        assert {r["task"] for r in result["rejected"]} == {"leak.md", "danger.md"}, result
        assert [a["task"] for a in result["auth_required"]] == ["auth.md"], result
        assert 1 <= result["lanes"] <= MAX_LANES, result
        assert (tmp_path / "done" / "clean.done.md").exists()
        assert (tmp_path / "done" / "leak.rejected.md").exists()
        assert (tmp_path / "done" / "danger.rejected.md").exists()
        assert (tmp_path / "auth-queue" / "auth.md").exists()

        evidence = (tmp_path / "outbox" / "clean" / "result.md").read_text(encoding="utf-8")
        assert "ภาษาไทย" in evidence and "✨" in evidence, evidence
    print("SELFTEST OK")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="AiPASS Bridge Coordinator")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--selftest", action="store_true")
    group.add_argument("--once", action="store_true")
    group.add_argument("--loop", action="store_true")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args()

    if args.selftest:
        selftest()
        return 0

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"config not found: {cfg_path} (copy config.example.yaml -> config.yaml)")
        return 2
    cfg = load_config(cfg_path)
    print(f"bridge_root = {cfg.get('bridge_root', './AI-Bridge')}")

    if args.once:
        scan_once(cfg)
        return 0

    interval = int(cfg.get("poll_seconds", 20))
    while True:
        scan_once(cfg)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
