"""进程内有界长轮询事件唤醒器（等待期间不持有数据库连接）。"""
import threading
import uuid


class AssistNotifier:
    """按 device_session_id 维护唤醒版本号，避免丢失在等待前刚到达的事件。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._versions: dict[uuid.UUID, int] = {}
        self._waiters: dict[uuid.UUID, set[threading.Event]] = {}

    def snapshot(self, device_session_id: uuid.UUID) -> int:
        with self._lock:
            return self._versions.get(device_session_id, 0)

    def notify(self, *device_session_ids: uuid.UUID | None) -> None:
        events: list[threading.Event] = []
        with self._lock:
            for dsid in device_session_ids:
                if dsid is None:
                    continue
                self._versions[dsid] = self._versions.get(dsid, 0) + 1
                waiters = self._waiters.get(dsid)
                if waiters:
                    events.extend(waiters)
        for ev in events:
            ev.set()

    def wait_for_change(self, device_session_id: uuid.UUID, since_version: int, timeout: float) -> bool:
        if timeout <= 0:
            return False
        ev = threading.Event()
        with self._lock:
            if self._versions.get(device_session_id, 0) != since_version:
                return True
            self._waiters.setdefault(device_session_id, set()).add(ev)
        try:
            return ev.wait(timeout=timeout)
        finally:
            with self._lock:
                waiters = self._waiters.get(device_session_id)
                if waiters is not None:
                    waiters.discard(ev)
                    if not waiters:
                        self._waiters.pop(device_session_id, None)


notifier = AssistNotifier()
