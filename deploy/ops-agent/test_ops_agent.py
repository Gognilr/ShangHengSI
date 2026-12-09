"""仅用虚构标准输出、临时收据及固定命令替身；真实进程演练另在一次性 VM。"""
import contextlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import ops_agent as ops


class HostAgentTest(unittest.TestCase):

    def test_release_context_binds_to_active_tag_and_never_accepts_a_path(self):
        self.assertEqual(ops.request({"action": "release_context"}), ("release_context", None, None))
        for extra in ({"path": "/tmp"}, {"image": "unknown"}, {"target_id": "app"}):
            with self.assertRaises(ops.Refused):
                ops.request({"action": "release_context", **extra})
        cid, img = "c"*64, "sha256:" + "a"*64
        daemon = ops.Docker()
        with mock.patch.object(daemon, "inventory", return_value={"app": (cid, {"state":"running"})}), \
             mock.patch.object(ops, "_release_space", return_value=(111, 222, False)), \
             mock.patch.object(ops, "_caddy_context", return_value=({}, None, False)):
            def answer(args, **unused):
                if args[0] == "inspect":
                    return f"true|aireview-backend:3.8.0|{img}\n".encode(), False
                self.assertEqual(args[0:6], ["image","ls","--no-trunc","--filter","reference=aireview-*:3.8.0","--format"])
                return f"aireview-backend|3.8.0|{img}\naireview-web|3.7.1|{img}\n".encode(), False
            with mock.patch.object(ops, "_run", side_effect=answer):
                result = daemon.release_context()
            self.assertEqual(result["installed_version"], "3.8.0")
            self.assertEqual(result["images"]["backend"], [img])
            self.assertEqual(result["images"]["web"], [])
            with mock.patch.object(ops, "_run", side_effect=[(f"true|aireview-backend:3.8.0|{img}".encode(), False),
                              (b"aireview-backend|3.8.0|sha256:" + b"f"*64, False)]):
                mismatch = daemon.release_context()
            self.assertIsNone(mismatch["installed_version"])
            self.assertFalse(any(mismatch["images"].values()))

    def test_masked_docker_mount_cannot_report_sandbox_free_space(self):
        with mock.patch.object(ops, "_run", return_value=(b'"/var/lib/docker"', False)), \
             mock.patch.object(ops, "_host_mount", return_value=(Path("/"), 11, b"ext4", [b"rw"])), \
             mock.patch.object(ops, "_free", side_effect=[(800,11), ValueError("masked"), (799,11)]) as free:
            self.assertEqual(ops._release_space(), (800,799,True))
            self.assertEqual(free.call_args_list[-1], mock.call(Path("/"),11))
        with mock.patch.object(ops, "_run", return_value=(b'"/var/lib/docker"', False)), \
             mock.patch.object(ops, "_host_mount", return_value=(Path("/var/lib/docker"), 12, b"btrfs", [])), \
             mock.patch.object(ops, "_free", side_effect=[(800,11), ValueError("masked")]):
            self.assertEqual(ops._release_space(), (800,None,None))

    def test_closed_protocol_and_bounded_log_counts(self):
        for body in ({"action": "status", "target_id": "app"}, {"action": "shell"},
                     {"action": "logs", "target_id": "../db"}, {"action": "restart", "target_id": "db",
                     "job_id": uuid.uuid4().hex}, {"action": "start", "target_id": "worker", "job_id": uuid.uuid4().hex}):
            with self.assertRaises(ops.Refused):
                ops.request(body)
        with self.assertRaises(ops.Refused):
            json.loads('{"action":"status","action":"logs"}', object_pairs_hook=ops.pairs)

        cid = "b" * 64
        seen = []
        def produce(args, **_):
            seen.append(args)
            # 只由测试替换底层 Docker 调用，写入固定虚构消息及一条超长行。
            return subprocess.Popen([sys.executable, "-c",
                "import sys; sys.stdout.write('ERROR sample-secret\\nWARNING sample-path\\n'+'x'*50000)"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        inventory = {"worker": (cid, {"state": "running"})}
        with mock.patch.object(ops, "_popen", side_effect=produce):
            counts = ops.Docker().logs(inventory, "worker")
        self.assertEqual(seen, [["logs", "--tail", "100", cid]])
        self.assertEqual(counts, {"target_id": "worker", "sampled_lines": 3, "errors": 1, "warnings": 1,
                                  "other": 1, "truncated": True})

    def test_receipt_is_idempotent_under_global_lock_and_recovers_without_replaying(self):
        entered, resume = threading.Event(), threading.Event()
        changes = []
        class FakeDocker:
            def inventory(self):
                return {"web": ("f"*64, {"state": "running", "actions": ["restart"]}),
                        "db": ("d"*64, {"state": "running"})}
            @contextlib.contextmanager
            def idle(self, _db):
                entered.set()
                if not resume.wait(5):
                    raise RuntimeError
                yield
            def change(self, act, cid):
                changes.append((act, cid))
            def verify(self, act, cid):
                assert changes == [(act, cid)]

        with tempfile.TemporaryDirectory() as d:
            daemon = ops.Agent(Path(d), FakeDocker())
            job_id = uuid.uuid4().hex
            req = {"action": "restart", "target_id": "web", "job_id": job_id}
            self.assertEqual(daemon.handle(req)["state"], "queued")
            self.assertTrue(entered.wait(3))
            try:
                self.assertEqual(daemon.handle(req)["state"], "running")
                for obj, error in (({**req, "target_id": "app"}, "CONFLICT"),
                                   ({**req, "job_id": uuid.uuid4().hex}, "BUSY")):
                    with self.assertRaises(ops.Refused) as caught:
                        daemon.handle(obj)
                    self.assertEqual(caught.exception.code, error)
            finally:
                resume.set()
            for _ in range(200):
                if daemon.receipt(job_id)["state"] == "succeeded":
                    break
                time.sleep(.01)
            self.assertEqual(daemon.handle(req)["state"], "succeeded")
            with daemon.database() as db:
                interrupted = uuid.uuid4().hex
                db.execute("INSERT INTO receipts VALUES(?, 'web', 'restart', 'running', 'RUNNING')", (interrupted,))
            after = ops.Agent(Path(d), FakeDocker())
            self.assertEqual(after.handle({"action": "job", "job_id": interrupted})["code"], "INTERRUPTED")
            self.assertEqual(after.handle(req)["code"], "OK")
            self.assertEqual(changes, [("restart", "f"*64)])


if __name__ == "__main__":
    unittest.main()
