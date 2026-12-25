"""扫描流水线测试：真图解码/重编码/EXIF 清理/缩略图，对象存储落临时目录。

这里不打桩 Pillow：扫描的要点正是「真实字节长什么样」，假图测不出 EXIF 是否被清掉。
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.modules.media.adapters.objects import LocalObjectStore
from app.modules.media.models import MediaAsset, MediaZone, ScanState, utcnow
from app.modules.media.scan import ScanRejected, scan_image
from app.modules.media.service import MediaService

OWNER = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture()
def store(tmp_path: Path) -> LocalObjectStore:
    return LocalObjectStore(tmp_path / "media")


def _jpeg_with_gps(size: tuple[int, int] = (640, 480)) -> bytes:
    image = Image.new("RGB", size, (200, 40, 40))
    exif = Image.Exif()
    exif[0x0112] = 1
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (28.0, 11.0, 15.0)
    gps[3] = "E"
    gps[4] = (112.0, 57.0, 3.0)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def _stage(
    session: Session,
    store: LocalObjectStore,
    raw: bytes,
    *,
    mime: str = "image/jpeg",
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
        mime=mime,
        size=len(raw),
        zone=MediaZone.QUARANTINE,
        scan_state=ScanState.SCANNING,
        upload_expires_at=utcnow(),
        completed_at=utcnow(),
    )
    session.add(asset)
    session.commit()
    return asset


def test_scan_clean_strips_exif_and_writes_thumbnail(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps())
        original_key = asset.object_key

        out = MediaService(session).scan_asset(asset.id, store=store)
        session.commit()

        assert out.zone == "clean"
        assert out.scan_state == "clean"
        assert out.width == 640
        assert out.height == 480
        assert out.url == f"/api/v1/media/{asset.id}/file"

        assert not store.exists(original_key)
        clean_key = next(iter(_keys(store, "clean")))
        assert store.exists(f"{clean_key}.thumb.webp")

        with Image.open(io.BytesIO(store.get(clean_key))) as cleaned:
            # 重编码之后 EXIF（含 GPS）必须为空：原图里有 28°N/112°E。
            assert len(cleaned.getexif()) == 0


def test_scan_rejects_undecodable_bytes(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        asset = _stage(session, store, b"not-an-image")
        original_key = asset.object_key
        out = MediaService(session).scan_asset(asset.id, store=store)
        session.commit()

        assert out.scan_state == "rejected"
        assert out.zone == "quarantine"
        assert list(_keys(store, "clean")) == []
        assert not store.exists(original_key)


def test_declared_mime_mismatch_is_rejected(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps(), mime="image/png")
        out = MediaService(session).scan_asset(asset.id, store=store)
        assert out.scan_state == "rejected"


def test_rescan_is_idempotent(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps())
        service = MediaService(session)
        first = service.scan_asset(asset.id, store=store)
        session.commit()
        clean_key = next(iter(_keys(store, "clean")))
        thumb = store.get(f"{clean_key}.thumb.webp")

        second = service.scan_asset(asset.id, store=store)
        session.commit()

        assert second.scan_state == first.scan_state == "clean"
        assert second.url == first.url
        assert store.get(f"{clean_key}.thumb.webp") == thumb


def test_missing_object_is_rejected_so_the_queue_keeps_moving(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """对象丢了要判拒绝，不能停在 SCANNING。

    旧行为是抛 409 让调用方重试，但队列按 created_at 升序取前 N 条：
    一条永远扫不动的资产会把队头堵死，后面真正传完的文件永远轮不到。
    """
    with session_factory() as session:
        asset = _stage(session, store, b"", store_bytes=False)
        out = MediaService(session).scan_asset(asset.id, store=store)
        session.commit()

        assert out.scan_state == "rejected"
        refreshed = session.get(MediaAsset, asset.id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.REJECTED


def test_missing_object_does_not_block_later_assets(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        _stage(session, store, b"", store_bytes=False)
        _stage(session, store, _jpeg_with_gps())
        service = MediaService(session)

        counts = service.scan_pending(store=store, limit=10)
        session.commit()

        assert counts == {"scanned": 2, "clean": 1, "rejected": 1, "skipped": 0}
        assert service.repo.list_scanning(10) == []


def test_scan_pending_mixes_clean_and_rejected(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        good = _stage(session, store, _jpeg_with_gps())
        bad = _stage(session, store, b"broken")
        counts = MediaService(session).scan_pending(store=store, limit=10)
        session.commit()

        assert counts == {"scanned": 2, "clean": 1, "rejected": 1, "skipped": 0}
        good_asset = session.get(MediaAsset, good.id)
        bad_asset = session.get(MediaAsset, bad.id)
        assert good_asset is not None and bad_asset is not None
        assert good_asset.scan_state is ScanState.CLEAN
        assert bad_asset.scan_state is ScanState.REJECTED


def test_scan_asset_keeps_original_until_commit_and_cleans_on_rollback(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """数据库回滚时原件不能丢，本轮写出的 clean/thumb 也要清掉，才能安全重试。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps())
        asset_id = asset.id
        original_key = asset.object_key

        out = MediaService(session).scan_asset(asset_id, store=store)
        assert out.scan_state == "clean"
        assert store.exists(original_key)
        assert list(_keys(store, "clean"))

        session.rollback()

        refreshed = session.get(MediaAsset, asset_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.SCANNING
        assert refreshed.object_key == original_key
        assert store.exists(original_key)
        assert list(_keys(store, "clean")) == []


def test_scan_pending_keeps_original_until_outer_commit_under_savepoints(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """scan_pending 里每条资产包在 savepoint 中，savepoint 退出不能提前消费外层清理队列。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps())
        asset_id = asset.id
        original_key = asset.object_key

        # SQLite 驱动默认在第一条 DML 才真正 BEGIN；先做一次无副作用写入，
        # 让 savepoint 嵌在真实事务里（PostgreSQL 的 SELECT 已开启事务）。
        session.execute(
            update(MediaAsset)
            .where(MediaAsset.id == asset_id)
            .values(updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )

        counts = MediaService(session).scan_pending(store=store, limit=10)
        assert counts == {"scanned": 1, "clean": 1, "rejected": 0, "skipped": 0}
        # savepoint 已退出，但外层事务尚未 commit，原件必须仍在。
        assert store.exists(original_key)
        assert list(_keys(store, "clean"))

        session.rollback()

        refreshed = session.get(MediaAsset, asset_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.SCANNING
        assert refreshed.object_key == original_key
        assert store.exists(original_key)
        assert list(_keys(store, "clean")) == []


def test_scan_pending_keeps_queues_when_another_asset_rolls_back(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """后一条资产的 savepoint 回滚，不能误清同批前面成功资产的清理队列。"""
    with session_factory() as session:
        first = _stage(session, store, _jpeg_with_gps())
        second = _stage(session, store, _jpeg_with_gps())
        first.updated_at = utcnow() - timedelta(minutes=1)
        second.updated_at = utcnow()
        first_original = first.object_key
        second_original = second.object_key
        first_id, second_id = first.id, second.id
        session.commit()
        # SQLite 驱动默认在第一条 DML 才真正 BEGIN；先做一次无副作用写入，
        # 让 savepoint 嵌在真实事务里（PostgreSQL 的 SELECT 已开启事务）。
        session.execute(
            update(MediaAsset)
            .where(MediaAsset.id == first_id)
            .values(updated_at=first.updated_at)
            .execution_options(synchronize_session=False)
        )

        class _FailKeyStore:
            def __init__(self, inner: LocalObjectStore, fail_key: str) -> None:
                self.inner = inner
                self.fail_key = fail_key

            def get(self, key: str) -> bytes:
                if key == self.fail_key:
                    raise RuntimeError("disk io")
                return self.inner.get(key)

            def put(self, key: str, data: bytes) -> None:
                self.inner.put(key, data)

            def delete(self, key: str) -> None:
                self.inner.delete(key)

            def exists(self, key: str) -> bool:
                return self.inner.exists(key)

        service = MediaService(session)
        counts = service.scan_pending(
            store=_FailKeyStore(store, second_original),  # type: ignore[arg-type]
            limit=10,
        )
        assert counts == {"scanned": 2, "clean": 1, "rejected": 0, "skipped": 1}
        # 第一条资产成功、第二条 savepoint 回滚：外层事务未回滚前，成功资产队列仍在。
        assert store.exists(first_original)
        assert list(_keys(store, "clean"))

        session.rollback()

        first_asset = session.get(MediaAsset, first_id)
        second_asset = session.get(MediaAsset, second_id)
        assert first_asset is not None and second_asset is not None
        assert first_asset.scan_state is ScanState.SCANNING
        assert second_asset.scan_state is ScanState.SCANNING
        assert store.exists(first_original)
        assert store.exists(second_original)
        assert list(_keys(store, "clean")) == []


def test_scan_pending_continues_when_retry_timestamp_update_fails(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """记录重试时间的 UPDATE 失败时只记告警，不能中断同批后续资产。"""
    with session_factory() as session:
        first = _stage(session, store, _jpeg_with_gps())
        second = _stage(session, store, _jpeg_with_gps())
        first.updated_at = utcnow() - timedelta(minutes=1)
        second.updated_at = utcnow()
        first_original = first.object_key
        second_id = second.id
        session.commit()

        class _FailKeyStore:
            def __init__(self, inner: LocalObjectStore, fail_key: str) -> None:
                self.inner = inner
                self.fail_key = fail_key

            def get(self, key: str) -> bytes:
                if key == self.fail_key:
                    raise RuntimeError("disk io")
                return self.inner.get(key)

            def put(self, key: str, data: bytes) -> None:
                self.inner.put(key, data)

            def delete(self, key: str) -> None:
                self.inner.delete(key)

            def exists(self, key: str) -> bool:
                return self.inner.exists(key)

        service = MediaService(session)

        def _fail_mark(_media_id: uuid.UUID) -> None:
            raise RuntimeError("db write failed")

        monkeypatch.setattr(service, "_mark_scan_attempt", _fail_mark)
        counts = service.scan_pending(
            store=_FailKeyStore(store, first_original),  # type: ignore[arg-type]
            limit=10,
        )
        session.commit()

        assert counts == {"scanned": 2, "clean": 1, "rejected": 0, "skipped": 1}
        assert store.exists(first_original)
        refreshed = session.get(MediaAsset, second_id)
        assert refreshed is not None
        assert refreshed.scan_state is ScanState.CLEAN
        assert list(_keys(store, "clean"))


def test_scan_asset_replaces_orphan_clean_object(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """上次崩溃留下的同名 clean 对象不能挡重试，内容不同要替换。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_gps())
        clean_key = f"clean/{OWNER}/{asset.id}/photo.jpg"
        store.put(clean_key, b"stale orphan")
        store.put(f"{clean_key}.thumb.webp", b"stale thumb")

        out = MediaService(session).scan_asset(asset.id, store=store)
        session.commit()

        assert out.scan_state == "clean"
        with Image.open(io.BytesIO(store.get(clean_key))) as cleaned:
            assert cleaned.size == (640, 480)
        with Image.open(io.BytesIO(store.get(f"{clean_key}.thumb.webp"))) as cleaned_thumb:
            assert cleaned_thumb.format == "WEBP"


def test_scan_pending_rotates_failed_asset_behind_peers(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """暂时失败的资产挪到队尾，不能让后面的同批资产一直饿着。"""
    with session_factory() as session:
        first = _stage(session, store, _jpeg_with_gps())
        second = _stage(session, store, _jpeg_with_gps())
        first_key = first.object_key
        first.updated_at = utcnow() - timedelta(minutes=5)
        second.updated_at = utcnow()
        session.commit()

        class _FailKeyStore:
            def __init__(self, inner: LocalObjectStore, fail_key: str) -> None:
                self.inner = inner
                self.fail_key = fail_key

            def get(self, key: str) -> bytes:
                if key == self.fail_key:
                    raise RuntimeError("disk io")
                return self.inner.get(key)

            def put(self, key: str, data: bytes) -> None:
                self.inner.put(key, data)

            def delete(self, key: str) -> None:
                self.inner.delete(key)

            def exists(self, key: str) -> bool:
                return self.inner.exists(key)

        service = MediaService(session)
        counts = service.scan_pending(store=_FailKeyStore(store, first_key), limit=1)  # type: ignore[arg-type]
        assert counts == {"scanned": 1, "clean": 0, "rejected": 0, "skipped": 1}

        counts = service.scan_pending(store=store, limit=1)
        session.commit()
        assert counts == {"scanned": 1, "clean": 1, "rejected": 0, "skipped": 0}
        second_asset = session.get(MediaAsset, second.id)
        assert second_asset is not None and second_asset.scan_state is ScanState.CLEAN

        counts = service.scan_pending(store=store, limit=1)
        session.commit()
        assert counts == {"scanned": 1, "clean": 1, "rejected": 0, "skipped": 0}
        first_asset = session.get(MediaAsset, first.id)
        assert first_asset is not None and first_asset.scan_state is ScanState.CLEAN


def test_scan_image_rejects_empty_and_unsupported() -> None:
    with pytest.raises(ScanRejected) as empty:
        scan_image(b"", "image/jpeg")
    assert empty.value.code == "MEDIA_EMPTY"

    gif = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 0)).save(gif, format="GIF")
    with pytest.raises(ScanRejected) as unsupported:
        scan_image(gif.getvalue(), "image/gif")
    assert unsupported.value.code == "MEDIA_FORMAT_UNSUPPORTED"


def _keys(store: LocalObjectStore, prefix: str) -> Iterator[str]:
    root = store.root
    if not root.exists():
        return
    for path in sorted(root.rglob("*")):
        if path.is_file():
            key = path.relative_to(root).as_posix()
            if key.startswith(prefix + "/"):
                yield key


def _jpeg_with_orientation(orientation: int = 6, size: tuple[int, int] = (640, 480)) -> bytes:
    """orientation=6 是「显示时顺时针转 90°」：文件里存 640×480，摆正后应为 480×640。"""
    image = Image.new("RGB", size, (200, 40, 40))
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def test_scan_applies_exif_orientation(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    """竖拍照片不能横躺：重编码丢掉 EXIF 之前必须先把像素摆正。"""
    with session_factory() as session:
        asset = _stage(session, store, _jpeg_with_orientation(6))

        out = MediaService(session).scan_asset(asset.id, store=store)
        session.commit()

        assert out.scan_state == "clean"
        assert (out.width, out.height) == (480, 640)
        clean_key = next(iter(_keys(store, "clean")))
        with Image.open(io.BytesIO(store.get(clean_key))) as cleaned:
            assert cleaned.size == (480, 640)
            assert len(cleaned.getexif()) == 0
