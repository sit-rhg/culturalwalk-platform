"""LocalObjectStore：原子写入、上传拒绝覆盖、扫描幂等覆盖、异常时清理临时文件。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.modules.media.adapters.objects import LocalObjectStore, ObjectAlreadyExists


def test_put_stream_refuses_to_overwrite_by_default(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    store.put("quarantine/a.jpg", b"first")

    with pytest.raises(ObjectAlreadyExists):
        store.put_stream("quarantine/a.jpg", (b"second",))

    assert store.get("quarantine/a.jpg") == b"first"
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [tmp_path / "quarantine" / "a.jpg"]


def test_put_overwrites_existing_object_for_scan_replay(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    store.put("clean/a.jpg", b"first")

    store.put("clean/a.jpg", b"second")

    assert store.get("clean/a.jpg") == b"second"
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [tmp_path / "clean" / "a.jpg"]


def test_put_stream_removes_temp_file_when_stream_fails(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)

    def broken() -> Iterator[bytes]:
        yield b"partial"
        raise RuntimeError("stream interrupted")

    with pytest.raises(RuntimeError, match="stream interrupted"):
        store.put_stream("quarantine/b.jpg", broken())

    assert not store.exists("quarantine/b.jpg")
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_put_removes_temp_file_when_stream_is_empty(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)

    store.put("quarantine/empty.jpg", b"")

    assert store.get("quarantine/empty.jpg") == b""
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [
        tmp_path / "quarantine" / "empty.jpg"
    ]
