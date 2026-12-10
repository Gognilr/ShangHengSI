"""虚构 OCR 金额格评分器、CPU 公平性和离线无线表影子专项，无生产模型调用。"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ocr_structure_gate as gate  # noqa: E402

FX = Path(__file__).parent / "fixtures/ocr_eval"


def sample():
    m, g = (gate.read(FX / n) for n in ("structure_inputs.json", "structure_gold.json"))
    return m, g, {"manifest": gate.digest(m), "mode": "fixture_replay",
                  "pages": [dict(id=p["id"], sha256=p["sha256"], elapsed_ms=0, cells=[], triggered=False,
                                 fallback=True) for p in m["pages"]]}


class StructureGate(unittest.TestCase):
    def test_frozen_inputs_and_false_confidence(self):
        m, g, a = sample()
        for p in m["pages"]:
            self.assertEqual(hashlib.sha256((FX/p["file"]).read_bytes()).hexdigest(), p["sha256"])
        b = deepcopy(a)
        wanted = g["pages"][1]["cells"]
        first = dict(wanted[0], trusted=True)
        b["pages"][1]["cells"] = [first]
        self.assertEqual(gate.score(m,g,b)["trusted_correct"], 1)
        for change in [dict(value="1860.0"), dict(unit="人民币万元"), dict(heading="合价"),
                       dict(loc="T1-R4-C1"), dict(bbox=wanted[2]["bbox"]), dict(unit_bbox=None)]:
            b["pages"][1]["cells"] = [first | change]
            self.assertIn("WRONG_TRUSTED_CELL", gate.compare(m,g,a,b)["blockers"])
        b["pages"][1]["cells"] = [first, first]
        self.assertEqual(gate.score(m,g,b)["trusted_wrong"], 2)
        b["pages"][1]["cells"] = []
        b["pages"][3].update(cells=[first], triggered=True)
        report = gate.compare(m,g,a,b)
        self.assertIn("FALSE_TRIGGER", report["blockers"])
        self.assertIn("SPURIOUS_CONTROL_MONEY", report["blockers"])
        self.assertEqual(report["candidate"]["p95_ms"], None)

    def test_cli_reports_no_go_without_numbers_from_replay(self):
        m,g,a = sample()
        with tempfile.TemporaryDirectory() as tmp:
            arm = Path(tmp)/"arm.json"
            arm.write_text(json.dumps(a))
            cli = subprocess.run([sys.executable, "-B", gate.__file__, "score",
                                  str(FX/"structure_inputs.json"), str(FX/"structure_gold.json"),
                                  str(arm), str(arm)], capture_output=True, text=True)
        self.assertEqual(cli.returncode, 2)
        result = json.loads(cli.stdout)
        self.assertEqual(result["decision"], "NO_GO")
        self.assertEqual(result["baseline"]["expected"],25)
        self.assertIsNone(result["candidate"]["p95_ms"])

    def test_group_and_page_integrity(self):
        m,g,a = sample()
        with self.assertRaises(ValueError):
            gate.inputs({**m, "pages": [*m["pages"], {**m["pages"][1], "id": "other", "split": "dev"}]})
        a["pages"].pop()
        with self.assertRaises(ValueError):
            gate.compare(m,g,a,a)
        m,g,a = sample()
        a["pages"][1]["sha256"] = "0"*64
        with self.assertRaises(ValueError):
            gate.score(m,g,a)

    def test_only_comparable_warm_cpu_can_report_time(self):
        m,g,a = sample()
        profile = dict(device="cpu", providers=["CPUExecutionProvider"], scope="decode+ocr+structure/warm/200dpi",
                       machine="synthetic-host", warmup=m["pages"][0]["sha256"], cpu_model="fixture-cpu",
                       affinity=[0,1], threads=2, logical_cpus=4, rapidocr="fake", opencv="fake", onnxruntime="fake",
                       pillow="fake", python="fake", ocr_sha256=["0"*64]*3)
        a.update(profile=profile, mode="offline_run", peak_rss_mib=100)
        b = deepcopy(a)
        self.assertEqual(gate.compare(m,g,a,b)["candidate"]["p95_ms"], 0)
        for change in [dict(device="gpu"), dict(affinity=[2,3]), dict(machine="other"),
                       dict(threads=1), dict(onnxruntime="other"), dict(scope="cold")]:
            b["profile"] = profile | change
            report = gate.compare(m,g,a,b)
            self.assertIsNone(report["baseline"]["p95_ms"])
            self.assertIn("CPU_MEASUREMENT_NOT_COMPARABLE",report["blockers"])
        a["profile"] = b["profile"] = profile | dict(providers=["CUDAExecutionProvider"])
        self.assertIsNone(gate.compare(m,g,a,b)["candidate"]["p95_ms"])

    def test_shadow_never_trusts_new_cells_or_reconstructs_ambiguous_amount(self):
        def line(t, x, y):
            return SimpleNamespace(text=t,bbox=[x,y,x+22,y+10],conf=.98)
        u = line("货币单位：人民币元", 0, 0)
        units = [("人民币元",u)]
        lines = [u] + [line(t, x*50, 20) for x,t in enumerate(gate.HEADERS)]
        for r in range(1,4):
            lines.extend(line(t,x*50,20+r*20) for x,t in enumerate([str(r),"材料甲","X","2","1.25","2.50"]))
        triggered, cells = gate.wireless_shadow(lines,units)
        self.assertTrue(triggered)
        self.assertEqual(len(cells),6)
        self.assertFalse(any(c["trusted"] for c in cells))
        self.assertEqual(cells[-1]["loc"], "T1-R4-C6")
        lines[-1].text="25.00"
        self.assertEqual(gate.wireless_shadow(lines,units), (True,[]))
        self.assertEqual(gate.wireless_shadow(lines,[]), (False,[]))


if __name__ == "__main__":
    unittest.main()
