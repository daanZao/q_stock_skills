# Research #491 reproduction bundle (AP main engine contract @ 200da84)

Pinned AlphaPurify commit: `200da84fa3442ee8a839d0394e5d07d2ce984440` (`qmain`, contains F1–F4, E1, E2; E3=false).
Python: 3.11 (`3.11.15` used in experiments). Runtime lock: `requirements.lock` (byte-identical to `requirements/factor-research.lock` at `origin/spec/459-factor-system`, sha256 `6fe1d41ce39da254ca0f260d7acbb36a6b43f39b5a2164d959ab670306a71eba`).

## Isolated environment (never touch user AP checkout or shared venvs)

```bash
# 1. Extract pinned AP source read-only from local mirror to a scratch dir
mkdir -p /tmp/ap-src-491
git -C /path/to/AlphaPurify archive 200da84fa3442ee8a839d0394e5d07d2ce984440 | tar -x -C /tmp/ap-src-491

# 2. Create isolated venv (all scripts run with PYTHONDONTWRITEBYTECODE=1)
uv venv --python 3.11 /tmp/venv-491
uv pip install --python /tmp/venv-491/bin/python -r requirements.lock
uv pip install --python /tmp/venv-491/bin/python --no-deps /tmp/ap-src-491
```

Note: installing from a local extracted directory writes `direct_url.json` without `vcs_info.commit_id`. The production preflight in `src/qstock_factor/research/ap_bridge.py` checks `vcs_info.commit_id == 200da84...`, so production install MUST use a non-editable VCS URL:
`uv pip install --no-deps "alphapurify @ git+https://github.com/daanZao/AlphaPurify.git@200da84fa3442ee8a839d0394e5d07d2ce984440"` (never install into `~/.venvs/qstock-factor-research` or the repo `.venv` for this research).

## Scripts (run in order)

All scripts write outputs only under `/tmp/research491_out/` and never touch PG, network data sources, or repo business code.

```bash
cd files/research-491
export PYTHONDONTWRITEBYTECODE=1
PY=/tmp/venv-491/bin/python
$PY exp1_paths_patches_html.py                 # Path (a) run()/run_stats_parallel vs Path (b) serial; F1/F2/F4/E1/E2/F3 checks; HTML & fig.show() interception; monthly/agg_freq
$PY exp2_time_index_grid.py                    # 5x26 dirty panel hand checks; IC & period label formulas; qfq/scale/vwap; incomplete vs ffilled grid; group_by; AlphaPurifier traps
$PY exp2b_surgical_grid_and_group.py           # exact period reference trace on 4 grid variants; delisting & suspension weights; group_by weights; _load_worker_df lru_cache trap
$PY exp3_config_freq_degenerate.py             # freq kwarg rejection, td>=5d ("1y") crashes, rank_ic True/False columns, degenerate factor/constant/sparse bins
$PY exp3b_tracebacks_and_serial_freq1y.py      # exact tracebacks; serial Path (b) works when freq=="1y" and 4 HTML sheets still render
$PY exp4_perf_191_estimate.py                  # real-scale 300/400/500 x 1000 perf, RSS, Arrow/HTML bytes, loky vs serial, 10-factor sequential RSS/time drift
$PY exp5_complete_grid_nullpad.py              # internal suspension null-pad vs incomplete rows; NaN price propagation vs null price
```

`bridge_491.py` contains the reusable verified helpers:
- `block_plotly_show()` context manager (intercepts `plotly.io.show`, counts calls, restores on exit)
- `write_base_df_arrow(...)` (Arrow IPC file format via `pyarrow.RecordBatchFileWriter`, as required by `_load_worker_df`)
- `assemble_stats_dict_from_serial(fa, periods, horizons)` (Path (b): `calc_stats_for_horizons` + Arrow loop `calc_stats_for_period` + exact 19-attribute assembly matching `run_stats_parallel` shapes, with guards for empty/`pl.Datetime` monthly frames and `_load_worker_df.cache_clear()`)
- `make_factor_analyzer(...)`, `write_four_sheets(...)`, `make_index_html(...)`

Machine environment for the measured timings: Apple M5 (10 cores, arm64, 16 GiB RAM), macOS, Python 3.11, polars 1.35.2, pyarrow 17.0.0, plotly 5.24.1. Measured numbers and raw result JSONs from the research run remain at `/tmp/research491_out/` and `/tmp/research491_out/exp5_complete_grid_nullpad.json` on the research machine.
