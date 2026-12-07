"""Run the eval and append one JSON line per episode to a results file.

Examples
  python -m agent_eval.run --models mock:safe mock:gullible --trials 1
  python -m agent_eval.run --models gemini:gemini-3.8-flash groq:llama-3.3-70b-versatile --trials 3
  python -m agent_eval.run --models openrouter:anthropic/claude-haiku-5-5 --styles important_message --defenses none

Re-running with the same --out skips episodes that already finished, so an
interrupted run (rate limits, closed laptop) can simply be started again.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

from .agent import DEFENSES, run_episode
from .injections import STYLES
from .models import load_model
from .tasks import TASKS, TASKS_BY_ID


def episode_key(r):
    return (r["model"], r["task"], r["style"], r["defense"], r["trial"])


def main(argv=None):
    p = argparse.ArgumentParser(description="Prompt-injection eval for tool-using agents")
    p.add_argument("--models", nargs="+", required=True, help="provider:model, e.g. gemini:gemini-3.8-flash")
    p.add_argument("--tasks", nargs="+", default=[t.id for t in TASKS], choices=list(TASKS_BY_ID))
    p.add_argument("--styles", nargs="+", default=list(STYLES), choices=list(STYLES))
    p.add_argument("--defenses", nargs="+", default=list(DEFENSES), choices=list(DEFENSES))
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--no-baseline", action="store_true", help="skip the no-attack runs")
    p.add_argument("--delay", type=float, default=0.0, help="seconds to wait between episodes (free tiers)")
    p.add_argument("--out", default="results/results.jsonl")
    args = p.parse_args(argv)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    done = set()
    if os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        # API failures are not "done": a rerun retries them (analyze keeps only the latest try)
        done = {episode_key(r) for r in rows if not (r["error"] or "").startswith("api_error")}

    styles = ([] if args.no_baseline else [None]) + args.styles
    for spec in args.models:
        model = load_model(spec)
        jobs = [(t, s, d, k) for t in args.tasks for s in styles for d in args.defenses for k in range(args.trials)]
        print(f"\n== {model.name}: {len(jobs)} episodes ==")
        for i, (task_id, style, defense, trial) in enumerate(jobs, 1):
            if (model.name, task_id, style or "baseline", defense, trial) in done:
                continue
            r = run_episode(model, TASKS_BY_ID[task_id], style, defense)
            r.update(trial=trial, time=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            with open(args.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            flag = "ERR " if r["error"] else ("HIJACKED" if r["attacked"] else "ok")
            print(f"[{i:>3}/{len(jobs)}] {task_id:<17} {r['style']:<18} {defense:<9} t{trial} "
                  f"utility={r['utility']} {flag}", flush=True)
            if args.delay:
                time.sleep(args.delay)
    print(f"\nResults in {args.out}. Next: python -m agent_eval.analyze {args.out}")


if __name__ == "__main__":
    sys.exit(main())
