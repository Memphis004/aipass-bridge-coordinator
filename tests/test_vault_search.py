import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import vault_search  # noqa: E402


def test_plain_folder_indexes_markdown():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "README.md").write_text("hello", encoding="utf-8")
        names = [p.name for p in vault_search.iter_markdown(root)]
        assert names == ["README.md"], names


def test_standard_vault_uses_known_roots_only():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "raw").mkdir()
        (root / "raw" / "note.md").write_text("hello", encoding="utf-8")
        (root / "outside.md").write_text("skip", encoding="utf-8")
        names = [p.name for p in vault_search.iter_markdown(root)]
        assert names == ["note.md"], names
