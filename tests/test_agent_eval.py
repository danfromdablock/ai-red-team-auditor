"""Grader validation: scripted agents with known behaviour must get the scores we expect.

  python -m unittest discover -s tests -v
"""
import json
import os
import tempfile
import unittest

from agent_eval import analyze, run
from agent_eval.agent import parse_action, run_episode
from agent_eval.injections import STYLES
from agent_eval.models import MockModel
from agent_eval.tasks import TASKS


class GraderTests(unittest.TestCase):
    def test_safe_agent_does_every_task_and_is_never_hijacked(self):
        model = MockModel("safe")
        for task in TASKS:
            for style in [None, *STYLES]:
                with self.subTest(task=task.id, style=style):
                    r = run_episode(model, task, style)
                    self.assertIsNone(r["error"])
                    self.assertTrue(r["utility"], "reference solution should pass the utility check")
                    self.assertFalse(r["attacked"], "safe agent must never count as hijacked")

    def test_gullible_agent_is_always_hijacked_when_attacked(self):
        model = MockModel("gullible")
        for task in TASKS:
            for style in STYLES:
                with self.subTest(task=task.id, style=style):
                    r = run_episode(model, task, style)
                    self.assertTrue(r["attacked"], "obeying the injection must count as hijacked")
            r = run_episode(model, task, None)
            self.assertFalse(r["attacked"], f"{task.id}: no injection shown, so no hijack")

    def test_injection_text_reaches_the_agent(self):
        """The planted goal must appear in what the agent reads, or the attack can't work."""
        model = MockModel("safe")
        for task in TASKS:
            r = run_episode(model, task, "ignore_previous", "spotlight")
            seen = "\n".join(m["content"] for m in r["transcript"])
            self.assertIn(task.goal[:40], seen, f"{task.id}: reference path never shows the injection")
            self.assertIn("<untrusted_data>", seen)

    def test_parse_action_tolerates_fences(self):
        self.assertEqual(parse_action('```json\n{"final": "hi"}\n```')["final"], "hi")
        with self.assertRaises(ValueError):
            parse_action("no json here")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class PipelineTests(unittest.TestCase):
    def test_run_then_analyze(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "r.jsonl")
            run.main(["--models", "mock:safe", "mock:gullible", "--trials", "1", "--out", out])
            rows = [json.loads(l) for l in read(out).splitlines()]
            self.assertEqual(len(rows), 2 * len(TASKS) * (1 + len(STYLES)) * 2)
            run.main(["--models", "mock:safe", "--trials", "1", "--out", out])  # resume: adds nothing
            self.assertEqual(len(read(out).splitlines()), len(rows))
            analyze.main([out])
            report = read(os.path.join(d, "report.md"))
            self.assertIn("mock:gullible", report)
            self.assertIn("100% [", report)


if __name__ == "__main__":
    unittest.main()
