from pathlib import Path

from taskledger.storage.atomic import atomic_create_text


def test_atomic_create_preserves_newline_bytes(tmp_path: Path) -> None:
    path = tmp_path / "receipt.json"
    contents = '{\r\n  "value": 1\n}\n'
    atomic_create_text(path, contents)
    assert path.read_bytes() == contents.encode("utf-8")
