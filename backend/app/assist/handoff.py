"""一次邀请仅在进程内交接。所有访问均在对应会话行锁内，进程丢失则停止建连。"""
import uuid
from dataclasses import dataclass, field
from threading import Lock, Timer

from app.assist.schemas import Handoff, SessionHeartbeatIn


@dataclass
class Pairing:
    viewer_id: str | None = None
    offer: Handoff | None = field(default=None, repr=False)
    generation: str | None = None
    claimed: bool = False
    consumed: bool = False
    target_connected: bool = False
    viewer_connected: bool = False

    def exchange(self, admin: bool, body: SessionHeartbeatIn) -> Handoff | None:
        if admin:
            if body.handoff or body.consumed_id:
                raise ValueError
            if body.viewer_id:
                if self.viewer_id and body.viewer_id != self.viewer_id:
                    raise ValueError
                self.viewer_id = body.viewer_id
            if body.state == "connected":
                if not self.claimed:
                    raise ValueError
                self.viewer_connected = True
            if self.offer:
                result, self.offer = self.offer, None
                self.claimed = True
                return result
        else:
            if body.viewer_id or not body.status_bar_visible:
                raise ValueError
            if body.handoff:
                if (self.generation or not self.viewer_id or body.handoff.viewer_id != self.viewer_id
                        or self.viewer_id == "C-" + body.handoff.host_id):
                    raise ValueError
                self.offer = body.handoff
                self.generation = body.handoff.invite_id
            if body.consumed_id:
                if not self.claimed or self.generation != body.consumed_id:
                    raise ValueError
                self.consumed = True
            if body.state == "connected":
                if not self.consumed:
                    raise ValueError
                self.target_connected = True
        return None


_lock = Lock()
_pending: dict[uuid.UUID, Pairing] = {}


def discard(sid: uuid.UUID) -> None:
    with _lock:
        _pending.pop(sid, None)


def begin(sid: uuid.UUID, seconds: float) -> None:
    with _lock:
        _pending[sid] = Pairing()
    expiry = Timer(seconds, discard, args=(sid,))
    expiry.daemon = True
    expiry.start()


def current(sid: uuid.UUID) -> Pairing | None:
    with _lock:
        return _pending.get(sid)
