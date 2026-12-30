"""Run with python -I -B -S test_multitag.py. Each CLI call starts fresh."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "examples" / "ride.jsonl"
TERMS = ROOT / "examples" / "tags.json"
DATA = [json.loads(line) for line in SAMPLE.read_text(encoding="utf-8").splitlines()]


def row(index=0, **changes):
    return {**DATA[index], **changes}


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.state = self.folder / "notes.json"
        self.input = self.folder / "input.jsonl"

    def call(self, *args, ok=True):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", ROOT / "multitag.py", *args],
            cwd=self.folder, capture_output=True, timeout=15)
        error = result.stderr.decode("utf-8")
        self.assertEqual(result.returncode, 0 if ok else 2, error)
        if ok:
            self.assertEqual(error, "")
        else:
            self.assertIn("error:", error)
            self.assertNotIn("Traceback", error)
        return result.stdout.decode("utf-8")

    def ingest(self, *rows, ok=True):
        self.input.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        result = self.call("ingest", self.state, self.input, ok=ok)
        if ok:
            return json.loads(result)["changed"]

    def show(self):
        return json.loads(self.call("show", self.state))["ride-01"]

    def find(self, *names, mode="overlap"):
        return json.loads(self.call("find", self.state, mode, *names))

    def effective(self):
        return json.loads(self.call("effective", self.state))

    def example(self, name):
        self.call("ingest", self.state, ROOT / "examples" / (name + ".jsonl"))

    def expected(self, name):
        return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))

    def test_effective_example_replay_and_undo(self):
        self.example("ride")
        self.assertEqual(self.effective(), self.expected("expected-ride.json"))
        self.example("manual")
        self.example("correction")
        self.example("replay")
        self.example("ride")
        self.assertEqual([r["tag_id"] for r in self.effective()["direct"]],
                         ["cycling", "park", "street"])
        self.call("undo", self.state, "ride-sample")
        self.example("ride")
        self.assertEqual(self.effective(), self.expected("expected-effective.json"))
        self.assertEqual(self.find("street"), {})
        self.assertTrue(self.find("street", mode="asset"))

    def test_effective_changes_source_and_preserves_gaps(self):
        self.ingest(row(end_ms=50), row(start_ms=50, end_ms=100, source="ai"))
        self.ingest(row(start_ms=25, end_ms=75, source="manual", batch_id="hand"))
        self.ingest(row(start_ms=35, end_ms=60, source="manual", status="rejected",
                        batch_id="review"))
        direct, = self.effective()["direct"]
        self.assertEqual(direct["segments"], [
            {"start_ms": 0, "end_ms": 25, "sources": ["rule"]},
            {"start_ms": 25, "end_ms": 35, "sources": ["manual", "rule"]},
            {"start_ms": 60, "end_ms": 75, "sources": ["ai", "manual"]},
            {"start_ms": 75, "end_ms": 100, "sources": ["ai"]}])

    def test_effective_omits_parent_conflict_and_suggestion(self):
        sun = row(4, status="accepted")
        rain = dict(sun, tag_id="rainy", label="雨天")
        self.ingest(sun, rain, row(tag_id="activity", label="活动"), row(1, status="suggested"))
        self.assertEqual(self.effective()["direct"], [])
        self.assertIn("activity", self.show()["accepted"])
        self.ingest(dict(rain, source="manual", batch_id="winner"))
        direct, = self.effective()["direct"]
        self.assertEqual(direct["tag_id"], "rainy")
        self.assertEqual(direct["whole_sources"], ["ai", "manual"])
        self.assertEqual(direct["segments"], [])

    def test_backup_contains_withdrawn_and_is_independent(self):
        for name in ("ride", "manual", "correction", "replay"):
            self.example(name)
        self.call("undo", self.state, "ride-sample")
        original = self.state.read_bytes()
        backup = self.folder / "private.json"
        self.call("backup", self.state, backup)
        self.assertEqual(json.loads(backup.read_bytes()), json.loads(original))
        self.assertIn("ride-sample", json.loads(backup.read_bytes())["batches"])
        self.assertEqual(json.loads(backup.read_bytes())["withdrawn"], ["ride-sample"])
        self.call("undo", self.state, "review-01")
        self.assertIn("glasses", self.show()["accepted"])
        self.assertEqual(json.loads(self.call("effective", backup)),
                         self.expected("expected-effective.json"))
        self.call("ingest", self.state, backup, ok=False)

    def test_restore_in_new_directory_replay_withdrawal_and_veto(self):
        for name in ("ride", "manual", "correction", "replay"):
            self.example(name)
        self.call("undo", self.state, "ride-sample")
        original = self.state
        saved = self.folder / "saved.json"
        self.call("backup", original, saved)
        before = saved.read_bytes()
        new = self.folder / "recovered"
        new.mkdir()
        self.state = new / "fresh.json"
        self.call("backup", saved, self.state)
        self.assertEqual(json.loads(before), json.loads(self.state.read_bytes()))
        for name in ("ride", "replay", "correction", "manual"):
            self.example(name)
        self.assertEqual(before, self.state.read_bytes())
        self.assertTrue(self.ingest(row(3, batch_id="fresh-detection", tag_id="eyewear")))
        self.assertEqual(self.effective(), self.expected("expected-effective.json"))
        self.assertIn("glasses", self.show()["whole"]["rejected"])
        self.assertEqual(json.loads(self.state.read_bytes())["withdrawn"], ["ride-sample"])
        self.assertEqual(before, saved.read_bytes())
        self.assertEqual(before, original.read_bytes())

    def test_history_distinguishes_withdrawn_from_rejected(self):
        for name in ("ride", "manual", "correction", "replay"):
            self.example(name)
        self.call("undo", self.state, "ride-sample")
        active = [json.loads(s) for s in self.call("export", self.state).splitlines()]
        history = [json.loads(s) for s in self.call("export", self.state, "--history").splitlines()]
        self.assertEqual(len(history), 11)
        self.assertEqual(len(active), 6)
        self.assertCountEqual([item["evidence"] for item in history if item["withdrawn"]], DATA)
        self.assertCountEqual([item["evidence"] for item in history if not item["withdrawn"]],
                              active)
        self.assertEqual({r["status"] for r in active if r["tag_id"] == "glasses"},
                         {"accepted", "rejected"})
        self.assertFalse(self.find("glasses", mode="asset"))
        self.assertEqual(self.effective(), self.expected("expected-effective.json"))

    def test_separate_output_files_are_exclusive(self):
        self.example("ride")
        before = self.state.read_bytes()
        output = self.folder / "effective.json"
        self.call("effective", self.state, "--out", output)
        self.assertEqual(json.loads(output.read_bytes()), self.expected("expected-ride.json"))
        self.call("effective", self.state, "--out", self.state, ok=False)
        self.call("backup", self.state, output, ok=False)
        self.call("backup", self.state, self.state, ok=False)
        self.call("show", output, ok=False)
        self.assertEqual(json.loads(output.read_bytes()), self.expected("expected-ride.json"))
        self.assertEqual(before, self.state.read_bytes())

    def test_demo_without_archive(self):
        self.assertIn("PASS", self.call())
        self.assertFalse(list(self.folder.iterdir()))

    def test_example_and_aliases(self):
        self.ingest(*DATA)
        self.assertEqual(self.find("street", "公园", mode="asset"), {"ride-01": None})
        self.assertEqual(self.find("街道", "park"), {})
        self.assertEqual(self.find("BIKE", "street", "eyewear"), {"ride-01": [[12000, 26000]]})
        self.assertEqual(self.find("骑车", "park", "眼镜"), {"ride-01": [[30000, 42000]]})
        self.assertEqual(self.show()["whole"]["suggested"], ["sunny"])
        self.assertFalse(self.find("晴天", mode="asset"))

    def test_boundaries_disjoint_assets_and_multispan(self):
        self.ingest(row(end_ms=50), row(start_ms=20, end_ms=80), row(start_ms=80, end_ms=90),
                    row(start_ms=91, end_ms=92), row(1, start_ms=90, end_ms=91),
                    row(1, asset_id="ride-02"))
        self.assertEqual(self.find("bike"), {"ride-01": [[0, 90], [91, 92]]})
        self.assertFalse(self.find("bike", "street"))
        self.assertEqual(self.find("bike", "street", mode="asset"), {"ride-01": None})

    def test_pairwise_overlap_is_insufficient(self):
        self.ingest(row(end_ms=10), row(start_ms=20, end_ms=30), row(1, end_ms=20),
                    row(2, start_ms=10, end_ms=30))
        for pair in (("bike", "street"), ("bike", "park"), ("street", "park")):
            self.assertTrue(self.find(*pair))
        self.assertFalse(self.find("bike", "street", "park"))

    def test_whole_without_time_is_not_localized(self):
        self.ingest(row(), row(1, start_ms=None, end_ms=None))
        self.assertTrue(self.find("street", "bike", mode="asset"))
        self.assertFalse(self.find("street", "bike"))
        self.assertFalse(self.find("street"))

    def test_rejection_survives_reload_new_batch_and_retry(self):
        self.ingest(*DATA)
        self.call("ingest", self.state, ROOT / "examples" / "correction.jsonl")
        self.ingest(row(3, tag_id="eyewear", batch_id="second"))
        self.assertFalse(self.ingest(*DATA))
        self.assertEqual(self.find("glasses", mode="asset"), {})
        self.assertIn("glasses", self.show()["whole"]["rejected"])
        self.call("undo", self.state, "ride-sample")
        self.assertFalse(self.find("glasses", mode="asset"))
        self.call("undo", self.state, "review-01")
        self.assertEqual(self.find("glasses"), {"ride-01": [[12000, 42000]]})

    def test_local_veto_and_parent_dedup(self):
        parent = row(tag_id="activity", label="活动")
        self.ingest(row(), parent)
        self.assertEqual(self.show()["accepted"], ["activity", "cycling"])
        self.ingest(dict(parent, status="rejected", start_ms=10, end_ms=12,
                         source="manual", batch_id="review"))
        self.assertEqual(self.find("activity"), {"ride-01": [[0, 10], [12, 60000]]})
        self.assertEqual(self.find("bike"), {"ride-01": [[0, 60000]]})

    def test_manual_edit_and_independent_batch_survive_undo(self):
        self.ingest(*DATA)
        self.ingest(row(source="manual", batch_id="hand", end_ms=35))
        self.ingest(row(2, batch_id="later"))
        self.call("undo", self.state, "ride-sample")
        before = self.state.read_bytes()
        self.assertFalse(self.ingest(*DATA))
        self.call("undo", self.state, "ride-sample")
        self.assertEqual(before, self.state.read_bytes())
        self.assertEqual(self.find("bike"), {"ride-01": [[0, 35]]})
        self.assertTrue(self.find("park"))
        self.assertFalse(self.find("street", mode="asset"))
        self.assertEqual(self.show()["segments"][0]["tags"]["manual"], ["cycling"])

    def test_tie_manual_precedence_and_veto(self):
        sun = row(4, status="accepted")
        rain = dict(sun, tag_id="rainy", label="雨天")
        self.ingest(sun, rain)
        self.assertEqual(self.show()["whole"]["conflicts"], ["rainy", "sunny"])
        self.assertFalse(self.show()["accepted"])
        self.ingest(dict(sun, source="manual", batch_id="review"))
        self.assertEqual(self.show()["accepted"], ["sunny"])
        self.ingest(dict(sun, source="manual", status="rejected", batch_id="fix"))
        self.assertEqual(self.show()["accepted"], ["rainy"])

    def test_idempotent_alias_and_export(self):
        self.assertTrue(self.ingest(row(tag_id="bike"), row(1), row()))
        before = self.state.read_bytes()
        self.assertFalse(self.ingest(row(1), row(label="骑车")))
        self.assertEqual(before, self.state.read_bytes())
        exported = self.call("export", self.state)
        self.assertCountEqual([json.loads(line) for line in exported.splitlines()], DATA[:2])

    def test_invalid_input_no_partial_write(self):
        self.ingest(row())
        before = self.state.read_bytes()
        first = row(1, batch_id="other")
        for changes in ({"end_ms": 0}, {"start_ms": -1}, {"start_ms": True},
                        {"start_ms": None}, {"end_ms": 1.2}, {"schema_version": True},
                        {"schema_version": 2}, {"batch_id": 5}, {"facet": "weather"},
                        {"source": "x"}, {"status": "x"}, {"source": "manual"},
                        {"asset_id": ""}, {"tag_id": "bike"}, {"unknown": 1},
                        {"batch_id": "different"}):
            with self.subTest(changes=changes):
                self.ingest(first, dict(first, **changes), ok=False)
                self.assertEqual(before, self.state.read_bytes())
        self.ingest(row(2), ok=False)
        self.call("undo", self.state, "missing", ok=False)
        self.assertEqual(before, self.state.read_bytes())

    def test_malformed_line_or_vocab_creates_no_archive(self):
        for bad in ("{", "", '{"tag_id":"a","tag_id":"b"}'):
            self.input.write_text(json.dumps(row()) + "\n" + bad + "\n", encoding="utf-8")
            self.call("ingest", self.state, self.input, ok=False)
            self.assertFalse(self.state.exists())
        terms = self.folder / "terms.json"
        for changes in ({"parent": "cycling"}, {"aliases": ["骑车"]}, {"parent": "unknown"}):
            data = json.loads(TERMS.read_text(encoding="utf-8"))
            data[0].update(changes)
            terms.write_text(json.dumps(data), encoding="utf-8")
            self.call("ingest", self.state, SAMPLE, "--vocab", terms, ok=False)
            self.assertFalse(self.state.exists())

    def test_partial_correction_and_suggestions(self):
        self.ingest(row(), row(1, status="suggested"))
        self.ingest(row(source="manual", status="rejected", start_ms=900, end_ms=1200,
                        batch_id="review"))
        self.ingest(row(batch_id="retry", source="ai"))
        self.assertEqual(self.find("activity"), {"ride-01": [[0, 900], [1200, 60000]]})
        self.assertEqual(self.show()["segments"][1]["tags"]["rejected"], ["cycling"])
        self.assertFalse(self.find("street", mode="asset"))
        self.assertEqual(self.show()["segments"][0]["tags"]["suggested"], ["street"])

    def test_custom_vocabulary_is_pinned_and_facet_must_match(self):
        terms = self.folder / "terms.json"
        data = json.loads(TERMS.read_text(encoding="utf-8"))
        data[1]["aliases"].append("pedal")
        terms.write_text(json.dumps(data), encoding="utf-8")
        self.call("ingest", self.state, SAMPLE, "--vocab", terms)
        terms.unlink()
        self.assertEqual(self.find("pedal"), {"ride-01": [[0, 60000]]})
        self.ingest(row(label="pedal", facet="place", batch_id="new"), ok=False)
        self.assertEqual(self.find("pedal"), {"ride-01": [[0, 60000]]})

    def test_busy_or_corrupt_archive_is_not_overwritten(self):
        self.ingest(*DATA)
        before = self.state.read_bytes()
        lock = self.folder / "notes.json.lock"
        lock.mkdir()
        self.call("undo", self.state, "ride-sample", ok=False)
        self.assertEqual(before, self.state.read_bytes())
        lock.rmdir()
        self.state.write_bytes(b'{"archive_version":1}')
        self.ingest(row(), ok=False)
        self.assertEqual(self.state.read_bytes(), b'{"archive_version":1}')


if __name__ == "__main__":
    unittest.main(verbosity=2)
