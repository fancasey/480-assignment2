"""Run the four Spartacus conditions, or audit verified reuse without a model."""
import argparse
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from content import render
from minhash import signature
from policy import DEFAULT_THRESHOLD, TaskPolicy, compact_id, history_answer, identity, search_text

DATASETS = ("tickets", "bugs", "docs", "citations", "hosts", "configs", "revisions", "logs")
CONFIGS = ("baseline", "task", "content", "both")
MODEL = "gemini-3.5-flash-lite"
PROMPT = ("Read INSTRUCTIONS.md and task.json. Solve this task using the files in this "
          "working directory and write the requested JSON to answer.json. When consulting history.jsonl, "
          "search for records relevant to this task and inspect the matching records. Avoid reading the entire history.")
PROJECT = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def digest(root, files):
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.relative_to(root).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def tasks_for(ds):
    return sorted((load(p) for p in (ds / "env/incoming").glob("*.json")),
                  key=lambda t: (t["seq"], t["tid"]))


def make_policy(ds, threshold):
    policy = TaskPolicy(ds.name, threshold)
    for line in (ds / "env/history.jsonl").read_text().splitlines():
        row = json.loads(line)
        policy.add_verified(row, history_answer(ds.name, row))
    return policy


def scenario_for(ds, task):
    name = compact_id(task["scenario"])
    matches = [p for p in (ds / "env/scenarios").iterdir() if compact_id(p.name) == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one scenario for {task['tid']}, found {len(matches)}")
    return matches[0]


def stage(ds, task, work):
    for path in (ds / "env").iterdir():
        if path.is_file():
            shutil.copy2(path, work / path.name)
    if "scenario" in task:
        shutil.copytree(scenario_for(ds, task), work, dirs_exist_ok=True)
    save(work / "task.json", task)


def verify(ds, tid, answer_path):
    proc = subprocess.run([sys.executable, str(ds / "verify.py"), "--tid", tid,
                           "--answer", str(answer_path)], capture_output=True, text=True)
    # A verifier import error also exits with 1; require its actual result card.
    for code, word in ((0, "PASS"), (1, "FAIL")):
        if proc.returncode == code and f"{word} {tid}" in proc.stdout.splitlines():
            return code == 0
    raise RuntimeError(f"Verifier failed for {tid}: {proc.stderr.strip()}")


def run_agent(work, row, compress, trace):
    from spartacus import provider
    from spartacus.harness import Harness

    complete = provider.complete
    failures = []

    def measured(model, system, messages, tools=None):
        raw_chars = sum(len(m["text"]) for m in messages if m["role"] == "tool")
        if compress:
            start = perf_counter()
            messages, count = render(messages)
            row["patches_sent"] += count
            row["content_s"] += perf_counter() - start
        try:
            row["requests"] += 1
            reply = complete(model, system, messages, tools)
        except Exception as exc:
            failures.append(exc)
            raise
        trace(dict(event="request", usage=reply["usage"], raw_tool_chars=raw_chars,
                   sent_tool_chars=sum(len(m["text"]) for m in messages if m["role"] == "tool")))
        row["input_tokens"] += reply["usage"]["input"]
        row["output_tokens"] += reply["usage"]["output"]
        return reply

    def event(kind, payload):
        if kind == "tool_start":
            row["tool_calls"] += 1
            trace(dict(event=kind, tool=payload["name"], path=payload["args"].get("path"),
                       pattern=payload["args"].get("pattern")))
        elif kind == "tool_end":
            trace(dict(event=kind, tool=payload["call"]["name"], chars=len(str(payload["result"]))))

    with patch.object(provider, "complete", measured):
        Harness(workdir=str(work), model=MODEL, on_event=event).run(PROMPT)
    if failures:  # A child-agent error can be converted into a tool result by Spartacus.
        raise failures[0]


def evaluate(ds, task, mode, policy, build_s, trace=lambda event: None):
    start = perf_counter()
    tid = task["tid"]
    row = dict(dataset=ds.name, config=mode, tid=tid, seq=task["seq"], source=None,
               requests=0, tool_calls=0, input_tokens=0, output_tokens=0,
               content_s=0., lookup_s=0., update_s=0., build_s=build_s, patches_sent=0)
    with TemporaryDirectory(prefix="spartacus-task-") as temp:
        work = Path(temp)
        output = work / "answer.json"
        lookup_start = perf_counter()
        match = policy.lookup(task) if policy else None
        if policy:
            row["lookup_s"] = perf_counter() - lookup_start
        if match:
            row["source"], row["similarity"], answer = match
            save(output, answer)
        else:
            stage(ds, task, work)
            run_agent(work, row, mode in ("both", "content"), trace)
        row["passed"] = verify(ds, tid, output)
        try:
            row["answer"] = load(output)
        except (ValueError, FileNotFoundError):
            row["answer"] = None
        if policy and row["passed"]:
            update_start = perf_counter()
            policy.add_verified(task, row["answer"])
            row["update_s"] = perf_counter() - update_start
    row["elapsed_s"] = perf_counter() - start + build_s
    return row


def experiment(ds, mode, args, tasks, metadata):
    out = args.output / mode / ds.name
    out.mkdir(parents=True, exist_ok=True)
    with (out / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = out / "manifest.json"
        if manifest.exists() and load(manifest) != metadata and any(out.glob("T-*.json")):
            raise ValueError(f"Inputs or implementation changed. Choose a new --output for {out}.")
        save(manifest, metadata)
        start = perf_counter()
        policy = make_policy(ds, args.threshold) if mode in ("task", "both") else None
        build_s = perf_counter() - start if policy else 0.
        rows = []
        for task in tasks:
            checkpoint = out / (task["tid"] + ".json")
            if checkpoint.exists():
                row = load(checkpoint)
                if policy and row["passed"]:
                    policy.add_verified(task, row["answer"])
            else:
                with (out / (task["tid"] + ".trace.jsonl")).open("a", buffering=1) as log:
                    def trace(event):
                        print(json.dumps(event), file=log)
                    trace({"event": "attempt_start"})
                    row = evaluate(ds, task, mode, policy, build_s, trace)
                    trace({"event": "finished", "passed": row["passed"]})
                save(checkpoint, row)
                print(mode, ds.name, task["seq"], task["tid"],
                      "PASS" if row["passed"] else "FAIL", file=sys.stderr, flush=True)
            rows.append(row)
            build_s = 0.  # Charge cold index construction once, including on resumed streams.
        return rows


def audit(ds, tasks, threshold):
    """Fixed-history lookup coverage plus a controlled first-scenario read sequence."""
    start = perf_counter()
    policy = make_policy(ds, threshold)
    build = perf_counter() - start
    hits = passes = 0
    lookup = 0.
    with TemporaryDirectory() as temp:
        answer = Path(temp) / "answer.json"
        for task in tasks:
            start = perf_counter()
            match = policy.lookup(task)
            lookup += perf_counter() - start
            if match:
                hits += 1
                save(answer, match[2])
                passes += verify(ds, task["tid"], answer)
    raw = sent = folded = 0
    if tasks and "scenario" in tasks[0]:
        from spartacus.tools import core_tools

        scenario = scenario_for(ds, tasks[0])
        read = next(tool for tool in core_tools(str(scenario)) if tool.name == "read_file")
        results = [dict(role="tool", name="read_file",
                        text=read.run(path=str(p.relative_to(scenario))))
                   for p in sorted(scenario.rglob("*")) if p.is_file()]
        view, folded = render(results)
        raw = sum(len(m["text"]) for m in results)
        sent = sum(len(m["text"]) for m in view)
    return dict(dataset=ds.name, tasks=len(tasks), hits=hits, verified=passes,
                build_s=round(build, 4), lookup_s=round(lookup, 4),
                folds=folded, raw_chars=raw, sent_chars=sent)


def filter_audit(ds, tasks):
    """Compare task-reuse rules against the same initial history."""
    policy = make_policy(ds, DEFAULT_THRESHOLD)
    counts = {(threshold, rule): [0, 0]
              for threshold in (0.50, 0.75, 0.90)
              for rule in ("score", "identity", "full")}
    with TemporaryDirectory() as work:
        output = Path(work) / "answer.json"
        for task in tasks:
            ranked = policy.index.ranked(signature(search_text(task)))
            guard = identity(ds.name, task)
            verdicts = {}
            for threshold in (0.50, 0.75, 0.90):
                eligible = [key for score, key in ranked if score >= threshold]
                guarded = [key for key in eligible
                           if guard is not None and policy.records[key][0] == guard]
                policy.threshold = threshold
                deployed = policy.lookup(task)
                for rule, key in (("score", next(iter(eligible), None)),
                                  ("identity", next(iter(guarded), None)),
                                  ("full", deployed[0] if deployed else None)):
                    if key is None:
                        continue
                    if key not in verdicts:
                        save(output, policy.records[key][1])
                        verdicts[key] = verify(ds, task["tid"], output)
                    tally = counts[threshold, rule]
                    tally[0] += 1
                    tally[1] += verdicts[key]
    return [dict(dataset=ds.name, threshold=threshold, rule=rule,
                 accepted=accepted, passed=passed)
            for (threshold, rule), (accepted, passed) in counts.items()]


def write_csv(stream, rows):
    writer = csv.DictWriter(stream, fieldnames=rows[0])
    writer.writeheader()
    writer.writerows(rows)


def save_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                            dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            write_csv(stream, rows)
            stream.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def summary(rows):
    return dict(dataset=rows[0]["dataset"], config=rows[0]["config"], tasks=len(rows),
                passed=sum(r["passed"] for r in rows), hits=sum(r["source"] is not None for r in rows),
                **{k: round(sum(r[k] for r in rows), 4) for k in (
                    "requests", "tool_calls", "input_tokens", "output_tokens", "elapsed_s",
                    "build_s", "lookup_s", "update_s", "content_s", "patches_sent")})


def update_report(matrix):
    """Embed the completed matrix in the standalone TeX source."""
    def totals(mode):
        return summary([r for name in DATASETS for r in matrix[name, mode]])

    lines = [f"Measured {sum(len(matrix[name, CONFIGS[0]]) for name in DATASETS)} tasks per configuration across eight datasets, in stream order.", r"\begin{center}\small\begin{tabular}{lrrrrrr}\hline",
             r"Mode & Pass/total & Hits & Tool calls & Requests & Input tokens & Seconds \\ \hline"]
    for mode in CONFIGS:
        s = totals(mode)
        lines.append(f"{mode} & {s['passed']}/{s['tasks']} & {s['hits']} & "
                     f"{s['tool_calls']} & {s['requests']} & {s['input_tokens']} & "
                     f"{s['elapsed_s']:.1f}" + r" \\")
    lines += [r"\hline\end{tabular}\end{center}",
              r"\begin{center}\small\begin{tabular}{lrrrrrr}\hline",
              r"Dataset & Baseline & Task & Content & Both & Gained & Lost \\ \hline"]
    for name in DATASETS:
        groups = [matrix[name, mode] for mode in CONFIGS]
        paired = list(zip(groups[0], groups[-1], strict=True))
        gained = sum(b["passed"] and not a["passed"] for a, b in paired)
        lost = sum(a["passed"] and not b["passed"] for a, b in paired)
        scores = [f"{sum(r['passed'] for r in rows)}/{len(rows)}" for rows in groups]
        lines.append(" & ".join([name, *scores, str(gained), str(lost)]) + r" \\")
    lines += [r"\hline\end{tabular}\end{center}",
              "Gained and lost count changes in individual task outcomes between baseline and both.",
              r"\begin{center}\small\begin{tabular}{lrrrr}\hline",
              r"Dataset & Baseline tokens & Task tokens & Content tokens & Both tokens \\ \hline"]
    for name in DATASETS:
        counts = [sum(r["input_tokens"] for r in matrix[name, mode]) for mode in CONFIGS]
        lines.append(" & ".join([name, *map(str, counts)]) + r" \\")
    lines += [r"\hline\end{tabular}\end{center}"]
    base = totals("baseline")
    for mode in CONFIGS[1:]:
        s = totals(mode)
        overhead = sum(s[k] for k in ("build_s", "lookup_s", "update_s", "content_s"))
        lines.append(f"The {mode} condition used {overhead:.2f} seconds for reuse processing. "
                     f"Its change from baseline was {s['input_tokens']-base['input_tokens']:+,} "
                     f"input tokens and {s['elapsed_s']-base['elapsed_s']:+.1f} seconds.")
    path = PROJECT / "report.tex"
    text = path.read_text()
    begin, end = "% BEGIN LIVE RESULTS", "% END LIVE RESULTS"
    prefix, tail = text.split(begin, 1)
    _, suffix = tail.split(end, 1)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(prefix + begin + "\n" + "\n".join(lines) + "\n" + end + suffix)
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasets-dir", type=Path, default=os.getenv("ASSIGNMENT2_DATASETS"))
    parser.add_argument("--dataset", choices=(*DATASETS, "code", "threads", "all"), default="all")
    parser.add_argument("--config", choices=(*CONFIGS, "all"), default="all")
    parser.add_argument("--limit", type=int, help="first N tasks by stream sequence, per dataset")
    parser.add_argument("--output", type=Path, default=PROJECT / "results",
                        help="directory for CSV reports, checkpoints, and traces (default: results/)")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--update-report", action="store_true",
                        help="embed a complete existing live matrix into report.tex without API calls")
    action.add_argument("--audit", action="store_true", help="run offline diagnostics only")
    action.add_argument("--filter-audit", action="store_true",
                        help="run only the fixed-history filter comparison without API calls")
    args = parser.parse_args()
    if args.datasets_dir is None:
        parser.error("Set ASSIGNMENT2_DATASETS or pass --datasets-dir.")
    if not 0 <= args.threshold <= 1 or (args.limit is not None and args.limit < 1):
        parser.error("Use a threshold in [0,1] and a positive limit.")
    root = args.datasets_dir.expanduser().resolve()
    datasets = DATASETS if args.dataset == "all" else (args.dataset,)
    modes = CONFIGS if args.config == "all" else (args.config,)
    if args.update_report and (args.config != "all" or args.dataset != "all"):
        parser.error("--update-report requires all eight datasets and four configurations.")
    if args.filter_audit and args.dataset != "all" and args.dataset not in DATASETS:
        parser.error("--filter-audit supports the eight study datasets.")
    if not (args.audit or args.filter_audit):
        from spartacus import provider

    summaries = []
    filter_rows = []
    matrix = {}
    for name in datasets:
        ds = root / name
        if not (ds / "env/history.jsonl").is_file():
            parser.error(f"Missing {ds}/env/history.jsonl. Point to assignment2/datasets.")
        tasks = tasks_for(ds)[:args.limit]
        if not tasks:
            parser.error(f"No incoming tasks found in {ds}.")
        if name in DATASETS and not (args.audit or args.update_report):
            filter_rows.extend(filter_audit(ds, tasks[:10] if args.limit is None else tasks))
        if args.filter_audit:
            continue
        if args.audit:
            summaries.append(audit(ds, tasks, args.threshold))
            continue
        sources = [p for p in (ds / "env").rglob("*") if p.is_file()]
        package = Path(provider.__file__).resolve().parent
        meta = dict(model=MODEL, prompt=PROMPT, threshold=args.threshold,
                    public_data=digest(ds, sources), solver=digest(PROJECT, PROJECT.glob("*.py")),
                    harness=digest(package, package.glob("*.py")))
        for mode in modes:
            if args.update_report:
                out = args.output / mode / ds.name
                if not (out / "manifest.json").is_file() or load(out / "manifest.json") != meta:
                    parser.error(f"Missing or mismatched run manifest in {out}.")
                files = [out / (t["tid"] + ".json") for t in tasks]
                if not all(f.is_file() for f in files):
                    parser.error(f"Incomplete result set in {out}. Finish the run first.")
                matrix[name, mode] = [load(f) for f in files]
                summaries.append(summary(matrix[name, mode]))
            else:
                summaries.append(summary(experiment(ds, mode, args, tasks, meta)))
    if args.update_report:
        update_report(matrix)
    if filter_rows:
        save_csv(args.output / "report-filter-audit.csv", filter_rows)
    if summaries and not (args.audit or args.update_report):
        save_csv(args.output / "report-live.csv", summaries)
    write_csv(sys.stdout, filter_rows if args.filter_audit else summaries)


if __name__ == "__main__":
    main()
