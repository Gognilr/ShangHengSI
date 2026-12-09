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
