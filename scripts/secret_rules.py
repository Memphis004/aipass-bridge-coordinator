"""Shared detection rules for the AiPASS Bridge scripts.

Single source of truth for secret scanning, unsafe-command (prompt-injection)
screening and the HUMAN_AUTH_ONLY decision. Both ``scan_secrets.py`` (the public
pre-push gate) and ``ai_bridge_coordinator.py`` (the runtime bridge) import this
module, so the README, the scanner and the coordinator can never drift apart.

Patterns are kept deliberately narrow: they match credential-shaped values, not
ordinary prose, so normal Thai/English text about "รหัสผ่าน" is never flagged.
"""
from __future__ import annotations

import re

# (compiled pattern, label) — anything matched must never reach a public repo.
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private_key"),
    (re.compile(r"\b1[A-Za-z0-9_-]{32}\b"), "google_drive_folder_id"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}\b"), "github_token"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"), "api_key"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "aws_access_key"),
    (re.compile(r"(?i)\bpassw(?:or)?d\s*[:=]\s*\S+"), "password"),
    (re.compile(
        r"(?i)\b(?:api[_-]?key|client[_-]?secret|access[_-]?token)\s*[:=]\s*[A-Za-z0-9_\-.]{12,}"
    ), "generic_secret"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "email"),
    (re.compile(r"\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b"), "private_ip"),
    (re.compile(r"\b[A-Za-z]:\\\\?Users\\\\?[^\\\s\"']+"), "windows_user_path"),
]

# Destructive shell/SQL instructions a task note must never smuggle in.
DANGEROUS_PATTERNS = [
    (re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r"), "rm_force"),
    (re.compile(r"(?i)\b(?:del|erase)\s+/[fsq]|\b(?:rd|rmdir)\s+/s"), "windows_delete"),
    (re.compile(r"(?i)\bremove-item\b[^\n]*(?:-recurse[^\n]*-force|-force[^\n]*-recurse)"),
     "powershell_delete"),
    (re.compile(r"(?i)\bformat\s+[a-z]:|\bmkfs\b|\bdiskpart\b"), "format_disk"),
    (re.compile(r"(?i)\bshutdown\b[^\n]*\s(?:/s|/r|-h|-r)\b"), "shutdown"),
    (re.compile(r"(?i)\bdrop\s+(?:table|database|schema)\b|\btruncate\s+table\b"), "drop_database"),
    (re.compile(r"(?i)\bgit\s+push\b[^\n]*(?:--force\b|\s-f\b)"), "git_force_push"),
    (re.compile(r":\(\)\s*\{.*\}\s*;:"), "fork_bomb"),
    (re.compile(r"(?i)\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|zsh|python[0-9.]*|powershell)\b"),
     "pipe_to_shell"),
]

# Tasks that genuinely need a human to type a password / solve a CAPTCHA.
HUMAN_AUTH_PATTERNS = [
    re.compile(
        r"(?i)\b(?:password|passwd|captcha|login required|sign in required|"
        r"two[- ]factor|2fa|one[- ]time code|verification code|otp)\b"
    ),
    re.compile(r"รหัสผ่าน|แคปชา|captcha|ยืนยันตัวตน|ยืนยันสองขั้น|รหัสยืนยัน|กรอกรหัส"),
]


def find_secrets(text: str) -> list[tuple[str, str]]:
    """Return ``(label, matched_text)`` for every secret-shaped value found."""
    hits: list[tuple[str, str]] = []
    for pattern, label in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((label, match.group(0)))
    return hits


def find_dangerous(text: str) -> list[tuple[str, str]]:
    """Return ``(label, matched_text)`` for destructive instructions found."""
    hits: list[tuple[str, str]] = []
    for pattern, label in DANGEROUS_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((label, match.group(0)))
    return hits


def needs_human_auth(text: str) -> bool:
    """True when the task needs a human to log in / pass a CAPTCHA."""
    return any(pattern.search(text) for pattern in HUMAN_AUTH_PATTERNS)
