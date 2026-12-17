"""Tests for SQLite persistence, batch wildcards, EF2/TXT import-export, SiteGrabber, and Scheduler."""

from __future__ import annotations

import time
from datetime import datetime

from idm.core.batch import (
    expand_batch_pattern,
    export_ef2,
    export_txt,
    import_ef2,
    import_txt,
)
from idm.core.grabber import SiteGrabber
from idm.core.models import CategoryConfig, DownloadItem, DownloadStatus, QueueConfig, SiteLogin
from idm.core.scheduler import SchedulerManager


def test_database_categories_queues_logins_settings(temp_env) -> None:
    tmp_path, db, _manager = temp_env

    cats = {c.name: c for c in db.load_categories()}
    assert {"Compressed", "Documents", "Music", "Programs", "Video", "General"} <= set(cats)
    assert db.resolve_category_for_filename("archive.7z").name == "Compressed"
    assert db.resolve_category_for_filename("movie.mkv").name == "Video"
    assert db.resolve_category_for_filename("unknown.xyz").name == "General"

    custom_cat = CategoryConfig(name="ISOs", extensions=["iso", "img"], save_dir=str(tmp_path / "isos"))
    db.save_category(custom_cat)
    assert db.resolve_category_for_filename("ubuntu.iso").name == "ISOs"
    assert db.delete_category("Compressed") is False  # built-in protected
    assert db.delete_category("ISOs") is True

    db.save_site_login(SiteLogin(host_pattern="*.example.org", username="alice", password="pw"))
    matched = db.find_login_for_url("https://dl.example.org/pack.zip")
    assert matched is not None and matched.username == "alice"

    s = db.load_settings()
    s.default_connections = 16
    s.theme = "dark"
    s.language = "vi"
    db.save_settings(s)
    s2 = db.load_settings()
    assert s2.default_connections == 16
    assert s2.theme == "dark"
    assert s2.language == "vi"


def test_batch_expansion_and_ef2_txt_roundtrip(tmp_path) -> None:
    num_urls = expand_batch_pattern("https://cdn.example.com/img_[01-04].jpg")
    assert num_urls == [
        "https://cdn.example.com/img_01.jpg",
        "https://cdn.example.com/img_02.jpg",
        "https://cdn.example.com/img_03.jpg",
        "https://cdn.example.com/img_04.jpg",
    ]

    alpha_urls = expand_batch_pattern("https://cdn.example.com/part_[a-c].zip")
    assert alpha_urls == [
        "https://cdn.example.com/part_a.zip",
        "https://cdn.example.com/part_b.zip",
        "https://cdn.example.com/part_c.zip",
    ]

    star_urls = expand_batch_pattern(
        "https://cdn.example.com/f_*.png",
        wildcard_type="numbers",
        start="1",
        end="3",
        wildcard_size=3,
    )
    assert star_urls == [
        "https://cdn.example.com/f_001.png",
        "https://cdn.example.com/f_002.png",
        "https://cdn.example.com/f_003.png",
    ]

    items = [
        DownloadItem(
            url="https://example.com/a.zip",
            referer="https://example.com/",
            cookies="sid=123",
            user_agent="TestUA",
            description="Item A",
        ),
        DownloadItem(url="https://example.com/b.pdf"),
    ]
    ef2_path = tmp_path / "list.ef2"
    assert export_ef2(items, ef2_path) == 2
    parsed = import_ef2(ef2_path)
    assert len(parsed) == 2
    assert parsed[0]["url"] == "https://example.com/a.zip"
    assert parsed[0]["referer"] == "https://example.com/"
    assert parsed[0]["cookies"] == "sid=123"
    assert parsed[0]["description"] == "Item A"

    txt_path = tmp_path / "urls.txt"
    assert export_txt(items, txt_path) == 2
    assert import_txt(txt_path) == ["https://example.com/a.zip", "https://example.com/b.pdf"]


def test_site_grabber_crawls_and_filters(http_server, temp_env) -> None:
    _tmp_path, db, _manager = temp_env
    grabber = SiteGrabber(db.load_settings())
    found = grabber.crawl(
        f"{http_server.base_url}/site/index.html",
        max_depth=1,
        same_domain_only=True,
        include_groups={"Images", "Documents", "Archives", "Videos"},
    )
    names = {f.filename for f in found}
    assert {"photo.jpg", "guide.pdf", "archive.zip", "clip.mp4"} <= names


def test_scheduler_queue_concurrency_and_schedule_tick(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    q = QueueConfig(
        name="ScheduledQueue",
        max_concurrent=2,
        schedule_enabled=True,
        start_time="10:30",
        schedule_mode="once",
    )
    db.save_queue(q)

    post_actions: list[tuple[str, str]] = []
    scheduler = SchedulerManager(
        db,
        manager,
        on_post_action=lambda qn, act: post_actions.append((qn, act)),
    )

    ids = []
    for i in range(3):
        s = manager.add_download(
            f"{http_server.base_url}/file/65536",
            filename=f"qfile_{i}.bin",
            save_dir=str(tmp_path / "qout"),
            queue_name="ScheduledQueue",
            start_immediately=False,
        )
        ids.append(s.id)

    scheduler.tick(now=datetime(2026, 12, 17, 10, 30, 0))
    assert scheduler.is_queue_running("ScheduledQueue") or all(
        manager.get_snapshot(i).status == DownloadStatus.COMPLETE for i in ids
    )

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if all(manager.get_snapshot(i).status == DownloadStatus.COMPLETE for i in ids):
            break
        time.sleep(0.05)

    for i in ids:
        assert manager.get_snapshot(i).status == DownloadStatus.COMPLETE
    assert db.get_queue("ScheduledQueue").schedule_enabled is False  # 'once' disables after trigger
