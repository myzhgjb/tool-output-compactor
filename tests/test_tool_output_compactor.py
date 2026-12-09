import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tool_output_compactor import (  # noqa: E402
    Budget,
    CompactionError,
    ToolOutputCompactor,
)


class TestBudget(unittest.TestCase):
    def test_default_budget(self):
        b = Budget()
        self.assertEqual(b.max_chars, 600)
        self.assertEqual(b.head_lines, 6)

    def test_reject_small_budget(self):
        with self.assertRaises(ValueError):
            Budget(max_chars=10)

    def test_reject_negative_head(self):
        with self.assertRaises(ValueError):
            Budget(head_lines=-1)


class TestCompaction(unittest.TestCase):
    def setUp(self):
        self.c = ToolOutputCompactor(Budget(max_chars=500, head_lines=3, tail_lines=3))

    def test_short_passthrough(self):
        r = self.c.compact("line1\nline2")
        self.assertEqual(r.text, "line1\nline2")
        self.assertEqual(r.dropped_lines, 0)
        self.assertEqual(r.ratio, 1.0)

    def test_long_text_compacted(self):
        text = "\n".join(f"INFO step {i} ok" for i in range(60))
        r = self.c.compact(text)
        self.assertLessEqual(len(r.text), 500)
        self.assertLess(r.compacted_chars, r.original_chars)
        self.assertGreater(r.ratio, 1.0)

    def test_critical_line_kept(self):
        lines = [f"INFO step {i} ok" for i in range(30)]
        lines[15] = "ERROR connection refused"
        r = self.c.compact("\n".join(lines))
        self.assertIn("ERROR connection refused", r.text)
        self.assertGreaterEqual(r.critical_kept, 1)

    def test_traceback_block_kept(self):
        lines = [f"INFO step {i} ok" for i in range(30)]
        lines[12:15] = ["Traceback (most recent call last):",
                        '  File "x.py", line 1', "ValueError: boom"]
        r = self.c.compact("\n".join(lines))
        self.assertIn("Traceback", r.text)
        self.assertIn("ValueError: boom", r.text)

    def test_dedupe_counted(self):
        text = "\n".join(["same message"] * 20)
        r = self.c.compact(text)
        self.assertGreater(r.deduped, 0)

    def test_anchors_generated(self):
        lines = [f"INFO unique step number {i} details" for i in range(50)]
        r = self.c.compact("\n".join(lines))
        self.assertGreater(len(r.anchors), 0)
        self.assertEqual(r.anchors[0].anchor_id, "A01")

    def test_expand_anchor(self):
        lines = [f"INFO unique step {i} payload" for i in range(50)]
        lines[20] = "WARNING unusual payload XYZ"
        r = self.c.compact("\n".join(lines))
        matched = [a for a in r.anchors if a.line_no == 21]
        if matched:
            self.assertEqual(self.c.expand(r, matched[0].anchor_id), matched[0].text)

    def test_expand_unknown_raises(self):
        lines = [f"INFO unique step {i} payload" for i in range(50)]
        r = self.c.compact("\n".join(lines))
        with self.assertRaises(CompactionError):
            self.c.expand(r, "ZZZ")

    def test_budget_hard_limit(self):
        for max_chars in (120, 300, 800):
            c = ToolOutputCompactor(Budget(max_chars=max_chars, head_lines=2, tail_lines=2))
            r = c.compact(ToolOutputCompactor._sample_log())
            self.assertLessEqual(len(r.text), max_chars)

    def test_compact_json(self):
        payload = {"events": [{"id": i, "msg": "ok", "ERROR": i == 42} for i in range(60)]}
        r = self.c.compact_json(payload)
        self.assertLessEqual(len(r.text), 500)
        self.assertIn("ERROR", r.text)

    def test_summarize_keys(self):
        r = self.c.compact(ToolOutputCompactor._sample_log())
        s = self.c.summarize(r)
        for key in ("ratio", "saved_chars", "critical_kept", "dropped_lines",
                    "deduped", "anchor_count", "truncated"):
            self.assertIn(key, s)

    def test_to_dict_serializable(self):
        r = self.c.compact(ToolOutputCompactor._sample_log())
        data = json.loads(json.dumps(r.to_dict(), ensure_ascii=False))
        self.assertEqual(data["original_lines"], r.original_lines)

    def test_audit_events(self):
        c = ToolOutputCompactor(Budget(max_chars=200), clock=lambda: 1.5)
        c.compact(ToolOutputCompactor._sample_log())
        self.assertEqual(len(c.events), 1)
        self.assertEqual(c.events[0]["ts"], 1.5)
        self.assertEqual(c.events[0]["action"], "compact")

    def test_none_input_raises(self):
        with self.assertRaises(CompactionError):
            self.c.compact(None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
