"""媒体扫描 worker 测试（V11-B03）。

覆盖：--once 单轮退出、空队列、正常图 clean + 缩略图 + 删原件、坏图
rejected + 隔离区脏文件清理、单轮异常不崩常驻循环、异常时回滚并返回非零。
"""

from __future__ import annotations

import io
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy.orm import Session, sessionmaker

from app.modules.media import worker as media_worker
from app.modules.media.adapters.objects import LocalObjectStore
from app.modules.media.models import MediaAsset, MediaZone, ScanState, utcnow

OWNER = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture()
def store(tmp_path: Path) -> LocalObjectStore:
    return LocalObjectStore(tmp_path / "media")


def _jpeg() -> bytes:
    image = Image.new("RGB", (320, 240), (200, 40, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _stage(
    session: Session,
    store: LocalObjectStore,
    raw: bytes,
    *,
    store_bytes: bool = True,
) -> MediaAsset:
    asset_id = uuid.uuid4()
    key = f"quarantine/{OWNER}/{asset_id}/photo.jpg"
    if store_bytes:
        store.put(key, raw)
    asset = MediaAsset(
        id=asset_id,
        owner_id=OWNER,
        object_key=key,
        filename="photo.jpg",
        mime="image/jpeg",
        size=len(raw),
        zone=MediaZone.QUARANTINE,
        scan_state=ScanState.SCANNING,
        upload_expires_at=utcnow(),
        completed_at=utcnow(),
    )
    session.add(asset)
    session.commit()
    return asset


def _keys(store: LocalObjectStore, prefix: str) -> Iterator[str]:
    root = store.root
    if not root.exists():
        return
    for path in sorted(root.rglob("*")):
        if path.is_file():
            key = path.relative_to(root).as_posix()
            if key.startswith(prefix + "/"):
                yield key


def test_main_once_processes_queue_and_exits_zero(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--once 模式扫完一轮就退出，且结果确实提交到了数据库。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg())
        asset_id = asset.id
        original_key = asset.object_key

    monkeypatch.setattr(media_worker, "SessionLocal", session_factory)
    monkeypatch.setattr(media_worker, "get_object_store", lambda: store)

    assert media_worker.main(["--once", "--limit", "5"]) == 0

    with session_factory() as session:
        refreshed = session.get(MediaAsset, asset_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.CLEAN
    assert not store.exists(original_key)
    clean_keys = [key for key in _keys(store, "clean") if not key.endswith(".thumb.webp")]
    assert len(clean_keys) == 1
    assert store.exists(f"{clean_keys[0]}.thumb.webp")


def test_run_once_returns_counts_for_empty_queue(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media_worker, "SessionLocal", session_factory)

    counts = media_worker.run_once(limit=10, store=store)

    assert counts == {"scanned": 0, "clean": 0, "rejected": 0, "skipped": 0}


def test_run_once_rejects_bad_image_and_removes_quarantine_object(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """损坏图片被判 rejected 后，隔离区里的脏文件必须一起清掉。"""
    with session_factory() as session:
        asset = _stage(session, store, b"not-an-image")
        asset_id = asset.id
        original_key = asset.object_key

    monkeypatch.setattr(media_worker, "SessionLocal", session_factory)

    counts = media_worker.run_once(limit=10, store=store)

    assert counts == {"scanned": 1, "clean": 0, "rejected": 1, "skipped": 0}
    with session_factory() as session:
        refreshed = session.get(MediaAsset, asset_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.REJECTED
    assert not store.exists(original_key)
    assert list(_keys(store, "quarantine")) == []
    assert list(_keys(store, "clean")) == []


def test_run_once_keeps_scanning_when_scan_raises_unexpectedly(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """存储/扫描抛非 AppError 时保留 SCANNING 与隔离区原件，下一轮重试。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg())
        asset_id = asset.id
        original_key = asset.object_key

    deleted: list[str] = []

    class _BoomStore:
        def get(self, _key: str) -> bytes:
            raise RuntimeError("disk io boom")

        def put(self, _key: str, _data: bytes) -> None:
            raise AssertionError("should not put")

        def delete(self, key: str) -> None:
            deleted.append(key)

        def exists(self, _key: str) -> bool:
            return True

    monkeypatch.setattr(media_worker, "SessionLocal", session_factory)

    counts = media_worker.run_once(limit=10, store=_BoomStore())  # type: ignore[arg-type]

    assert counts == {"scanned": 1, "clean": 0, "rejected": 0, "skipped": 1}
    with session_factory() as session:
        refreshed = session.get(MediaAsset, asset_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.SCANNING
    assert deleted == []
    assert store.exists(original_key)

    # 故障恢复后同一资产能被正常清扫，原件此时才删除。
    counts = media_worker.run_once(limit=10, store=store)
    assert counts == {"scanned": 1, "clean": 1, "rejected": 0, "skipped": 0}
    assert not store.exists(original_key)


def test_run_forever_logs_transient_error_and_keeps_polling(
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """单轮异常不能终止常驻循环；下一轮仍会被调度。"""

    class _StopAfterWaits(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.wait_calls = 0

        def wait(self, timeout: float | None = None) -> bool:
            self.wait_calls += 1
            if self.wait_calls >= 2:
                self.set()
            return self.is_set()

    stop = _StopAfterWaits()
    outcomes = [RuntimeError("db jitter"), {"scanned": 0, "clean": 0, "rejected": 0, "skipped": 0}]
    calls = 0

    def _fake_run_once(**_kwargs: object) -> dict[str, int]:
        nonlocal calls
        calls += 1
        outcome = outcomes[calls - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(media_worker, "run_once", _fake_run_once)

    with caplog.at_level("ERROR", logger="app.modules.media.worker"):
        media_worker.run_forever(interval=0, limit=1, store=store, stop_event=stop)

    assert calls == 2
    assert stop.wait_calls == 2
    assert "本轮媒体扫描失败" in caplog.text


def test_run_forever_backs_off_when_batch_is_all_skipped(
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """整批都是 skipped 时没有推进，不能 0ms 忙等。"""

    class _StopAfterOneWait(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.wait_calls = 0

        def wait(self, timeout: float | None = None) -> bool:
            self.wait_calls += 1
            self.set()
            return True

    stop = _StopAfterOneWait()
    calls = 0

    def _fake_run_once(**_kwargs: object) -> dict[str, int]:
        nonlocal calls
        calls += 1
        return {"scanned": 0, "clean": 0, "rejected": 0, "skipped": 5}

    monkeypatch.setattr(media_worker, "run_once", _fake_run_once)

    media_worker.run_forever(interval=0, limit=1, store=store, stop_event=stop)

    assert calls == 1
    assert stop.wait_calls == 1


def test_retry_delay_backs_off_and_caps_with_jitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media_worker.random, "uniform", lambda _low, high: high)

    assert media_worker._retry_delay(0, 3) == 0.0
    assert media_worker._retry_delay(1.0, 1) == pytest.approx(1.2)
    assert media_worker._retry_delay(1.0, 2) == pytest.approx(2.4)
    assert media_worker._retry_delay(2.0, 10) == pytest.approx(72.0)


def test_run_forever_grows_backoff_across_skipped_batches(
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float | None] = []

    class _StopAfterThreeWaits(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout)
            if len(waits) >= 3:
                self.set()
            return self.is_set()

    monkeypatch.setattr(media_worker.random, "uniform", lambda _low, high: 1.0)
    monkeypatch.setattr(
        media_worker,
        "run_once",
        lambda **_kwargs: {"scanned": 1, "clean": 0, "rejected": 0, "skipped": 1},
    )

    media_worker.run_forever(interval=1.0, limit=1, store=store, stop_event=_StopAfterThreeWaits())

    assert waits == [1.0, 2.0, 4.0]


def test_main_once_returns_nonzero_when_scan_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(**_kwargs: object) -> dict[str, int]:
        raise RuntimeError("db down")

    monkeypatch.setattr(media_worker, "run_once", _boom)

    assert media_worker.main(["--once"]) == 1
