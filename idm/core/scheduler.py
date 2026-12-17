"""Queue runner and schedule manager for IDM Copy."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Callable

from .database import Database
from .engine import DownloadManager
from .models import ACTIVE_STATUSES, DownloadStatus, QueueConfig


class SchedulerManager:
    """Manages active download queues, concurrency limits, schedules, and post-actions."""

    def __init__(
        self,
        db: Database,
        manager: DownloadManager,
        on_post_action: Callable[[str, str], None] | None = None,
        on_queue_state_changed: Callable[[], None] | None = None,
    ) -> None:
        self.db = db
        self.manager = manager
        self.on_post_action = on_post_action
        self.on_queue_state_changed = on_queue_state_changed

        self._lock = threading.RLock()
        self._running_queues: set[str] = set()
        self._queues_had_work: set[str] = set()
        self._triggered_keys: set[tuple[str, str, str]] = set()

        self.manager.subscribe("status_changed", self._on_download_status_changed)

    def is_queue_running(self, queue_name: str) -> bool:
        with self._lock:
            return queue_name in self._running_queues

    def active_queues(self) -> list[str]:
        with self._lock:
            return sorted(self._running_queues)

    def start_queue(self, queue_name: str) -> None:
        """Start processing downloads in queue_name up to its concurrency limit."""
        with self._lock:
            self._running_queues.add(queue_name)
            self._queues_had_work.discard(queue_name)

        # Mark non-complete items in this queue as QUEUED so they run cleanly in order
        items = self.manager.get_all_snapshots()
        for item in items:
            if item.queue_name == queue_name and item.status in (
                DownloadStatus.PAUSED,
                DownloadStatus.STOPPED,
                DownloadStatus.ERROR,
            ):
                with self.manager._lock:
                    live = self.manager._items.get(item.id)
                    if live and live.status in (
                        DownloadStatus.PAUSED,
                        DownloadStatus.STOPPED,
                        DownloadStatus.ERROR,
                    ):
                        live.status = DownloadStatus.QUEUED
                        self.db.save_download(live)
                        self.manager._notify_updated(live)

        self._pump_queue(queue_name)
        if self.on_queue_state_changed:
            self.on_queue_state_changed()

    def stop_queue(self, queue_name: str) -> None:
        """Stop an active queue and pause all active downloads belonging to it."""
        with self._lock:
            was_running = queue_name in self._running_queues
            self._running_queues.discard(queue_name)
            self._queues_had_work.discard(queue_name)

        for item in self.manager.get_all_snapshots():
            if item.queue_name == queue_name and item.status in ACTIVE_STATUSES:
                self.manager.pause_download(item.id, DownloadStatus.PAUSED, wait=False)

        if was_running and self.on_queue_state_changed:
            self.on_queue_state_changed()

    def stop_all_queues(self) -> None:
        for q_name in self.active_queues():
            self.stop_queue(q_name)

    def _on_download_status_changed(self, item) -> None:
        if item.status not in ACTIVE_STATUSES and self.is_queue_running(item.queue_name):
            self._pump_queue(item.queue_name)

    def _pump_queue(self, queue_name: str) -> None:
        with self._lock:
            if queue_name not in self._running_queues:
                return
            queue_cfg = self.db.get_queue(queue_name) or QueueConfig(name=queue_name)

        items = [
            it
            for it in self.manager.get_all_snapshots()
            if it.queue_name == queue_name
        ]
        items.sort(key=lambda it: (it.queue_order, it.created_at))

        active = [it for it in items if it.status in ACTIVE_STATUSES]
        queued = [it for it in items if it.status == DownloadStatus.QUEUED]

        slots = max(1, queue_cfg.max_concurrent) - len(active)
        started_any = False
        for candidate in queued[: max(0, slots)]:
            with self._lock:
                self._queues_had_work.add(queue_name)
            self.manager.start_download(candidate.id)
            started_any = True

        if not active and not queued and not started_any:
            with self._lock:
                self._running_queues.discard(queue_name)
                had_work = queue_name in self._queues_had_work
                self._queues_had_work.discard(queue_name)

            if self.on_queue_state_changed:
                self.on_queue_state_changed()

            if had_work and queue_cfg.post_action != "none" and self.on_post_action:
                self.on_post_action(queue_name, queue_cfg.post_action)

    def startup(self) -> None:
        """Start any queues configured with 'Start on IDM startup'."""
        for q in self.db.load_queues():
            if q.start_on_launch:
                self.start_queue(q.name)

    def tick(self, now: datetime | None = None) -> None:
        """Check scheduled queue start/stop windows; call roughly once per second."""
        current = now or datetime.now()
        hm = current.strftime("%H:%M")
        date_key = current.strftime("%Y-%m-%d")
        weekday_bit = 1 << current.weekday()

        # Trim stale keys from previous dates
        with self._lock:
            self._triggered_keys = {k for k in self._triggered_keys if k[2] == f"{date_key}:{hm}"}

        for q in self.db.load_queues():
            if not q.schedule_enabled:
                continue
            if q.schedule_mode == "weekly" and not (q.days_mask & weekday_bit):
                continue

            start_key = (q.name, "start", f"{date_key}:{hm}")
            if hm == q.start_time and start_key not in self._triggered_keys:
                self._triggered_keys.add(start_key)
                self.start_queue(q.name)
                if q.schedule_mode == "once":
                    q.schedule_enabled = False
                    self.db.save_queue(q)

            stop_key = (q.name, "stop", f"{date_key}:{hm}")
            if q.stop_time_enabled and hm == q.stop_time and stop_key not in self._triggered_keys:
                self._triggered_keys.add(stop_key)
                self.stop_queue(q.name)
