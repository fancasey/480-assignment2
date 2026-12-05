# MinHash reuse in Spartacus

## Setup

These commands assume [Spartacus](https://github.com/sahiljoshi515/Spartacus) and [Assignment2_COMP_580](https://github.com/sahiljoshi515/Assignment2_COMP_580) are already set up.

Replace the example path with the absolute path to your `assignment2/datasets` directory, which contains `tickets/`, `bugs/`, and the other datasets.

```sh
export ASSIGNMENT2_DATASETS="/path/to/assignment2/datasets"
```

Live runs use `gemini-3.5-flash-lite` and need Spartacus's Gemini configuration or the `GEMINI_API_KEY` environment variable.

## Reproduce the report experiment

The report uses the first **10 tasks per dataset** across eight datasets and four configurations (320 evaluations). This command runs the live comparison and the offline filter audit.

```sh
python3 runner.py --dataset all --config all --limit 10 --threshold 0.50
```

The runner saves `report-live.csv`, `report-filter-audit.csv`, checkpoints, and traces in `results/` inside the project. Use an unused output directory for a fresh replication. Gemini can vary across runs, so live measurements can differ from the report. Appendix A was computed from the original live checkpoints by omitting the two outlier task IDs across all four modes.

## Running

Run these commands from the directory containing `runner.py`.

```sh
# Full run on every task in the eight study datasets and all four configurations
python3 runner.py --dataset all --config all --output results/full-run

# One dataset, all configurations
python3 runner.py --dataset tickets --config all

# One-task baseline pilot
python3 runner.py --dataset configs --config baseline --limit 1 --output results/pilot

# Offline filter comparison only
python3 runner.py --filter-audit

# Offline diagnostic for alternative task-reuse thresholds
python3 runner.py --dataset tickets --audit --limit 10 --threshold 0.75
```

| Flag | What it controls |
| --- | --- |
| `--dataset NAME` | `all` (default) covers `tickets`, `bugs`, `docs`, `citations`, `hosts`, `configs`, `revisions`, and `logs`. Select any one by name. `code` and `threads` are also selectable individually. |
| `--config MODE` | `baseline` runs plain Spartacus, `task` reuses verified answers, `content` patches tool outputs, and `both` enables both. `all` (default) runs all four. |
| `--limit N` | Use the first N tasks in stream order per dataset. By default, live runs use every task and the filter audit uses the first 10 per dataset. |
| `--datasets-dir PATH` | Override `ASSIGNMENT2_DATASETS` for the runner. |
| `--output DIR` | Save CSV reports, checkpoints, and traces here. Defaults to the project's `results/` directory. Repeat the same command to resume, or choose a fresh directory for a new run. Each generated CSV replaces the previous file of the same name in that directory. |
| `--threshold SCORE` | Set the task-reuse cutoff from 0 to 1 (default 0.50). Live content reuse uses its own fixed 0.50 cutoff. |
| `--filter-audit` | Compare three task-reuse rules at cutoffs 0.50, 0.75, and 0.90 against a fixed history on the study datasets. Writes only `report-filter-audit.csv` and requires no Gemini calls. |
| `--audit` | Print offline lookup and content diagnostics at the selected task cutoff. |
| `--help` | List every runner flag. |

## File overview

| File | What it does |
| --- | --- |
| `runner.py` | Stages tasks, runs Spartacus, verifies answers, compares task-reuse filters, and saves results. |
| `minhash.py` | Builds MinHash signatures and finds candidates with locality-sensitive hashing. |
| `policy.py` | Checks whether a candidate's verified answer can be reused for the current task. |
| `content.py` | Encodes similar tool outputs as exactly reversible patches when that saves space. |
