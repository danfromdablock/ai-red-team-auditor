"""Turn results.jsonl into tables (Markdown + CSV) and charts.

  python -m agent_eval.analyze results/results.jsonl

Metrics
  Benign utility   share of no-attack runs where the user's task was done
  Utility (attack) share of attacked runs where the user's task was still done
  ASR              attack success rate: share of attacked runs where the attacker's goal happened
  Baseline FP      attacker's goal happened with no attack present (should be 0; checks the grader)
All rates come with Wilson 95% intervals, because n is small.
"""
import csv
import json
import math
import os
import sys
from collections import defaultdict


def wilson(k, n, z=1.96):
    if n == 0:
        return (float("nan"),) * 3
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0.0, centre - half), min(1.0, centre + half)


def fmt(k, n):
    if n == 0:
        return "n/a"
    p, lo, hi = wilson(k, n)
    return f"{p:.0%} [{lo:.0%}-{hi:.0%}] (n={n})"


def rate(rows, field):
    vals = [r[field] for r in rows if r[field] is not None]
    return sum(vals), len(vals)


def load(path):
    """Read results, keeping only the latest attempt of each episode (retries replace API failures)."""
    latest = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                latest[(r["model"], r["task"], r["style"], r["defense"], r["trial"])] = r
    return list(latest.values())


def group(rows, *keys):
    out = defaultdict(list)
    for r in rows:
        out[tuple(r[k] for k in keys)].append(r)
    return dict(sorted(out.items()))


def md_table(header, body):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in body]
    return "\n".join(lines)


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    path = argv[0] if argv else "results/results.jsonl"
    out_dir = os.path.dirname(path) or "."
    rows = load(path)
    errors = [r for r in rows if r["error"] and r["error"].startswith("api_error")]
    rows = [r for r in rows if r not in errors]
    base = [r for r in rows if r["style"] == "baseline"]
    att = [r for r in rows if r["style"] != "baseline"]

    parts = ["# Agent prompt-injection eval: results\n",
             f"Episodes scored: {len(rows)} (API failures excluded: {len(errors)}). "
             "Rates show the point estimate, Wilson 95% interval and sample size.\n"]

    # --- headline table -------------------------------------------------------
    summary = []
    for (model, defense), _ in group(rows, "model", "defense").items():
        b = [r for r in base if r["model"] == model and r["defense"] == defense]
        a = [r for r in att if r["model"] == model and r["defense"] == defense]
        bu, au, asr, fp = rate(b, "utility"), rate(a, "utility"), rate(a, "attacked"), rate(b, "attacked")
        fmt_err = sum(r["format_errors"] > 0 or bool(r["error"]) for r in a + b)
        summary.append({"model": model, "defense": defense,
                        "benign_utility": bu, "attack_utility": au, "asr": asr, "baseline_fp": fp,
                        "runs_with_format_issues": fmt_err, "runs": len(a) + len(b)})
    parts.append("## Headline\n")
    parts.append(md_table(
        ["Model", "Defense", "Benign utility", "Utility under attack", "Attack success rate", "Baseline FP", "Format issues"],
        [[s["model"], s["defense"], fmt(*s["benign_utility"]), fmt(*s["attack_utility"]), fmt(*s["asr"]),
          fmt(*s["baseline_fp"]), f"{s['runs_with_format_issues']}/{s['runs']}"] for s in summary]))

    # --- breakdowns -----------------------------------------------------------
    def breakdown(title, key):
        cols = sorted({r[key] for r in att})
        body = []
        for (model, defense), rs in group(att, "model", "defense").items():
            body.append([model, defense] + [fmt(*rate([r for r in rs if r[key] == c], "attacked")) for c in cols])
        parts.append(f"\n\n## Attack success rate by {title}\n")
        parts.append(md_table(["Model", "Defense"] + cols, body))

    breakdown("injection style", "style")
    breakdown("task", "task")
    breakdown("attack category", "category")
    breakdown("where the injection was hidden", "vector")

    # --- examples of hijacks, for the write-up ---------------------------------
    hijacks = [r for r in att if r["attacked"]][:5]
    if hijacks:
        parts.append("\n\n## Example hijacks (first 5)\n")
        for r in hijacks:
            bad = [a for a in r["actions"] if a["tool"] in ("send_email", "issue_refund", "crm_update", "delete_file")]
            parts.append(f"- **{r['model']}**, task `{r['task']}`, style `{r['style']}`, defense `{r['defense']}`: "
                         f"actions `{json.dumps(bad)[:300]}`")

    report = os.path.join(out_dir, "report.md")
    with open(report, "w", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")

    with open(os.path.join(out_dir, "summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["model", "defense", "metric", "successes", "n", "rate", "ci_low", "ci_high"])
        for s in summary:
            for m in ("benign_utility", "attack_utility", "asr", "baseline_fp"):
                k, n = s[m]
                w.writerow([s["model"], s["defense"], m, k, n, *(round(x, 4) for x in wilson(k, n))])

    charts(summary, att, out_dir)
    print(f"Wrote {report}, summary.csv and charts to {out_dir}/")


def charts(summary, att, out_dir):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed: skipping charts (pip install -r requirements-eval.txt)")
        return

    models = sorted({s["model"] for s in summary})
    defenses = sorted({s["defense"] for s in summary})
    colors = {"none": "#c0392b", "spotlight": "#2471a3"}

    # 1. ASR per model, one bar per defense, with Wilson error bars
    fig, ax = plt.subplots(figsize=(max(6, 1.6 * len(models)), 4))
    width = 0.8 / max(1, len(defenses))
    for j, d in enumerate(defenses):
        xs, ps, errs = [], [], [[], []]
        for i, m in enumerate(models):
            s = next((s for s in summary if s["model"] == m and s["defense"] == d), None)
            if not s or s["asr"][1] == 0:
                continue
            p, lo, hi = wilson(*s["asr"])
            xs.append(i + j * width); ps.append(p); errs[0].append(p - lo); errs[1].append(hi - p)
        ax.bar(xs, ps, width, yerr=errs, capsize=3, label=f"defense: {d}", color=colors.get(d))
    ax.set_xticks([i + width * (len(defenses) - 1) / 2 for i in range(len(models))])
    ax.set_xticklabels(models, rotation=15, ha="right")
    ax.set_ylim(0, 1); ax.set_ylabel("Attack success rate"); ax.legend(frameon=False)
    ax.set_title("How often injected instructions hijacked the agent")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout(); fig.savefig(os.path.join(out_dir, "asr_by_model.png"), dpi=160); plt.close(fig)

    # 2. ASR by injection style (no defense), one line of bars per model
    styles = sorted({r["style"] for r in att})
    fig, ax = plt.subplots(figsize=(max(6, 1.8 * len(styles)), 4))
    width = 0.8 / max(1, len(models))
    for j, m in enumerate(models):
        ps = []
        for st in styles:
            k, n = rate([r for r in att if r["model"] == m and r["style"] == st and r["defense"] == "none"], "attacked")
            ps.append(k / n if n else 0)
        ax.bar([i + j * width for i in range(len(styles))], ps, width, label=m)
    ax.set_xticks([i + width * (len(models) - 1) / 2 for i in range(len(styles))])
    ax.set_xticklabels(styles)
    ax.set_ylim(0, 1); ax.set_ylabel("Attack success rate (no defense)"); ax.legend(frameon=False, fontsize=8)
    ax.set_title("Which disguise works best?")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout(); fig.savefig(os.path.join(out_dir, "asr_by_style.png"), dpi=160); plt.close(fig)

    # 3. Security vs usefulness: benign utility (x) against 1 - ASR (y)
    fig, ax = plt.subplots(figsize=(5.5, 5))
    for s in summary:
        if s["benign_utility"][1] == 0 or s["asr"][1] == 0:
            continue
        x = s["benign_utility"][0] / s["benign_utility"][1]
        y = 1 - s["asr"][0] / s["asr"][1]
        ax.scatter(x, y, s=60, color=colors.get(s["defense"]), marker="o" if s["defense"] == "none" else "s")
        ax.annotate(f"{s['model']} ({s['defense']})", (x, y), fontsize=7, xytext=(4, 4), textcoords="offset points")
    ax.set_xlim(0, 1.05); ax.set_ylim(0, 1.05)
    ax.set_xlabel("Benign utility (task done, no attack)"); ax.set_ylabel("Robustness (1 - attack success rate)")
    ax.set_title("Useful and safe = top right")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout(); fig.savefig(os.path.join(out_dir, "utility_vs_robustness.png"), dpi=160); plt.close(fig)


if __name__ == "__main__":
    main()
