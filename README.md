# MinHash reuse in Spartacus

## Setup

These commands assume [Spartacus](https://github.com/sahiljoshi515/Spartacus) and [Assignment2_COMP_580](https://github.com/sahiljoshi515/Assignment2_COMP_580) are already set up.

Replace the example path with the absolute path to your `assignment2/datasets` directory, which contains `tickets/`, `bugs/`, and the other datasets.

```sh
export ASSIGNMENT2_DATASETS="/path/to/assignment2/datasets"
```

Live runs use `gemini-3.5-flash-lite` and need Spartacus's Gemini configuration or the `GEMINI_API_KEY` environment variable.

## Reproduce the report experiment

The report uses the first **10 tasks per dataset** across eight datasets and four configurations (320 evaluations). The first command runs the live comparison. The next reproduces the offline task-policy comparison and content threshold sweep, and Appendix B replay using the generated baseline traces.

```sh
python3 runner.py --dataset all --config all --limit 10 --threshold 0.50 \
  --output ../report-run > ../report-live.csv
python3 analysis/filter_audit.py > ../report-filter-audit.csv
python3 analysis/content_replay.py "$ASSIGNMENT2_DATASETS" ../report-run/baseline \
  > ../report-content-replay.csv
```

Use an unused output directory for a fresh replication. Gemini can vary across runs, so live measurements and baseline replay results can differ from the report. Appendix A was computed from the original live checkpoints by omitting the two outlier task IDs across all four modes. The runner's `--update-report` flag rewrites the live tables in an older layout.

## Running

Run these commands from the directory containing `runner.py`.

```sh
# Full run on every task in the eight study datasets and all four configurations
python3 runner.py --dataset all --config all --output ../full-run

# One dataset, all configurations
python3 runner.py --dataset tickets --config all

# One-task baseline pilot
python3 runner.py --dataset configs --config baseline --limit 1

# Offline diagnostic for alternative task-reuse thresholds
python3 runner.py --dataset tickets --audit --limit 10 --threshold 0.75
```

| Flag | What it controls |
| --- | --- |
| `--dataset NAME` | `all` (default) covers `tickets`, `bugs`, `docs`, `citations`, `hosts`, `configs`, `revisions`, and `logs`. Select any one by name. `code` and `threads` are also selectable individually. |
| `--config MODE` | `baseline` runs plain Spartacus, `task` reuses verified answers, `content` patches tool outputs, and `both` enables both. `all` (default) runs all four. |
| `--limit N` | Run the first N tasks in stream order per dataset. Omit for every task. |
| `--datasets-dir PATH` | Override `ASSIGNMENT2_DATASETS` for the runner. |
| `--output DIR` | Save checkpoints and traces here. Defaults to `../minhash-results-v2`. Repeat the same command to resume or choose a fresh directory for a new run. |
| `--threshold SCORE` | Set the task-reuse cutoff from 0 to 1 (default 0.50). Live content reuse uses its own fixed 0.50 cutoff. |
| `--audit` | Run local diagnostics without Gemini calls. |
| `--help` | List every runner flag. |

## File overview

| File | What it does |
| --- | --- |
| `runner.py` | Stages tasks, runs Spartacus, verifies answers, saves checkpoints and traces, and prints CSV summaries. |
| `minhash.py` | Builds MinHash signatures and finds candidates with locality-sensitive hashing. |
| `policy.py` | Checks whether a candidate's verified answer can be reused for the current task. |
| `content.py` | Encodes similar tool outputs as exactly reversible patches when that saves space. |
| `analysis/filter_audit.py` | Compares task-reuse filters and thresholds against a fixed history. |
| `analysis/content_replay.py` | Replays reconstructible baseline request prefixes and sweeps content thresholds on fixed corpus reads. |
| `report.tex`, `report.pdf` | LaTeX source and compiled report. |
