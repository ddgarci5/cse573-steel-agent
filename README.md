# Agentic AI for Design of Steel Structural Members

Course project for CSE 573 (Semantic Web Mining), Arizona State University, Fall 2026 (Group 13, Project 18).

The goal is an engineering **decision-support** agent: it takes a natural-language steel member design problem, turns it into a typed design case,
retrieves the governing AISC 360-22 provisions, calls deterministic Python design tools, searches candidate W-shapes, verifies every required limit state,
and writes an auditable report for a human engineer. **It does not replace a licensed engineer.**

Two rules shape the whole repository:
1. **The language model never computes structural numbers.** It interprets, plans and explains. Every capacity comes from the deterministic code in `steelagent/`, and no section is recommended unless every required check passes there.
2. **No result is typed in by hand.** Every number in this README comes from a script in this repo and a saved file under `results/`.

## Current status

| Component | Status | Evidence |
|---|---|---|
| **System A**: deterministic solver (tension D2, compression E3 + E7, flexure F2 + F3, shear G2.1, exhaustive lightest-section search), LRFD, A992, rolled W-shapes | built and validated | max absolute error vs AISC Manual tables 0.446% (324 cases), 0.929% (378), 0.433% (1,200); vs AISC Design Examples 0.47% (9 strength checks), 4 of 4 selections exact. `results/validation_20261112T000516Z/validation_summary.json` |
| **Dataset B** + **System B**: synthetic cases labeled by the solver; Decision Tree and gradient-boosting baseline that shortlists sections for System A to re-check | built, evaluated on synthetic data | `results/system_b_baseline_20261112T001158Z/` |
| **System C** pilot: LLM only, no tools, 13 Design Example problems | done (local qwen3.5:9b, ASU Voyager qwen38-27b and gemma4-31b-it, two output caps) | `results/system_c_cap_comparison_20261113T025850Z/` |
| **First agent slice** (System D steps Parse + Calculate): typed `DesignCase`, LLM extraction, deterministic routing to the solver, scored against AISC on the 13 Design Example problems | built and scored (qwen38-27b 39 of 39 final answers correct, gemma4-31b-it 36 of 39 with 3 abstentions, 0 unsafe; templated texts, so an easy test) | `results/first_slice_20261113T045951Z/`, `results/first_slice_verification_20261113T061505Z/` |
| **Dataset D**, human-written test split | intake kit built (writer guide, CSV template, validator, source link list); **no items yet** | `datasets/D_instructions/` |
| **DesignCase v2** (L, Lx, Ly, Kx, Ky; code computes Lc = K x L; range validation) and slice rerun | built; slice v2 39 of 39 exact DesignCases for both models (v1: 39 and 36) | `results/first_slice_v2_20261201T211350Z/SCORES.md` |
| **Agent pipeline** (LangGraph: parse, validate, plan, calculate, independent verify with at most 2 retries then abstain, deterministic report) and **Streamlit demo** | built; full-pipeline run on the 13 Design Example problems: 39 of 39 correct and verified for each model, 0 unsafe, 0 abstentions (templated texts, so an easy test) | `results/pipeline_eval_20261201T212845Z/SCORES.md`, `results/demo_runs/` |
| Error analysis of every failed System C and slice run | done | `results/error_analysis.md` |
| Human-written prompt runner | built; `dylan_prompts.csv` is empty until a person fills it | `eval/run_human_prompts.py` |
| Provision index (RAG), LoRA | **planned, not started** | `CLAUDE.md` sections 9 to 11 |

### Results at a glance
- **Solver vs published values.** Agreement is within AISC's three-significant-figure rounding on every Manual-table check (above). The solver does not implement E4, F4/F5, block shear, connections or Chapter H (see "Limitations").
- **System B** (synthetic data; HistGB shortlist of 10 sections, then System A re-check): the true lightest passing weight is in the shortlist for 1.0000 of in-range test cases (compression and flexure). Out-of-range (longer lengths): 1.0000 compression, 0.9985 flexure. Mean solver calls per case 1.35 (compression) and 1.22 (flexure) vs 132.3 and 126.2 for System A stopping at the first pass. The Decision Tree is weaker out of range on flexure (recall@10 0.9115). These scores are on an easy synthetic task, so treat them as an upper bound, not expected real-world accuracy. The classifier alone is not safe (false-pass rate 0.12% to 0.16% in range); recommendations are only returned after System A re-checks them.
- **System C (no tools).** With a 4,000-token output cap, gemma4-31b-it answers all 27 strength runs and 15 of 27 are within 1% of AISC; qwen38-27b answers 17 of 27 and 7 of 27 are within 1%. Selection matches the AISC section in 8 of 12 (Gemma) and 3 of 12 (Qwen) runs, and some answers are sections that do not exist or fail a System A check. Outputs differ between repeats even at temperature 0. Full table, per-problem errors and caveats: `results/SESSION_SUMMARY.md`.

## Repository layout
Folders are grouped below as CODE, DATA and EVALUATIONS (nothing was moved; the headings are a reading guide).

### CODE
```
steelagent/        System A, the deterministic engine: shapes.py, materials.py, tension.py, compression.py, flexure.py, search.py
  validation/      scripts that check the solver against AISC Manual tables and the Design Examples
  tests/           pytest suite (34 tests; run from steelagent/)
agent/             System D, the agent
  design_case.py   typed DesignCase (v2: L, Lx, Ly, Kx, Ky; code computes Lc = K x L), range validation, domain flags
  extract.py       LLM extraction prompts (extract-v1 frozen, extract-v2) and the one-retry parser
  llm.py           ASU Voyager client (key from the gitignored .env)
  checks.py        required-checks map: member type -> limit state -> AISC 360-22 section -> required inputs
  route.py, calc.py   deterministic routing and the Calculate node (all numbers from steelagent)
  verify.py        independent verifier: re-derives the AISC equations, checks completeness, optimality and that every report number traces to a tool output
  report.py        deterministic report template (+ optional LLM summary whose numbers must already be in the report)
  pipeline.py      the LangGraph graph: parse -> validate -> plan -> calculate -> verify (<= 2 retries, then abstain) -> report
  tests/           pytest suite (agent/; run from agent/)
app/               Streamlit demo (streamlit_app.py) and record_presets.py
ml/                Dataset B generator and the System B baseline
```

### DATA
```
datasets/
  C_benchmark/     13 AISC Design Example problems: parameters and published answers only (our own JSON), plus the gold DesignCases
  B_synthetic/     generated by ml/dataset_b.py (not in git)
  D_instructions/  Dataset D intake kit; human_test/dylan_prompts.csv is the hand-written prompt file (filled by a person, never by an LLM)
steelagent/data/   the AISC Shapes Database goes here (not in git)
references/        LOCAL ONLY, never committed (see "Copyright")
```

### EVALUATIONS
```
eval/              runners and scorers: System C, first slice (v1, v2), full pipeline (pipeline_eval.py), human prompts (run_human_prompts.py), error analysis, pre-push audit
results/           every experiment output, timestamped, with meta.json (git hash, versions, prompt and scorer hashes); results/demo_runs/ are the saved demo runs
presentation/      figures for slides
```
`CLAUDE.md` records the project rules, scope and backlog.

### Run the demo
```
.venv/Scripts/python.exe -m streamlit run app/streamlit_app.py
```
Live mode calls ASU Voyager for the Parse step only (needs `.env`). Replay mode (sidebar) loads a saved run from `results/demo_runs/` and makes no network call; use it if the network fails.
`python app/record_presets.py` re-records the four preset runs.

## Setup
Python 3.12 or newer (developed and pinned on 3.14.7). Windows is the tested platform.
```
uv venv --python 3.14 .venv
uv pip install --python .venv/Scripts/python -r requirements.txt     # on macOS/Linux: .venv/bin/python
```
Activate the environment (`.venv\Scripts\activate`) and use `python` in the commands below.

External pieces, none of which are in the repository:
- **AISC Shapes Database v16.0** (free Excel file): see "Data sources". Save it as `steelagent/data/aisc-shapes-database-v16_0.xlsx` (underscore in the version).
- **poppler `pdftotext`** (only for re-parsing the Manual tables; the xpdf build bundled with Git for Windows is rejected on purpose): `scoop install poppler`.
- **Ollama** (only for the local System C run): `scoop install ollama`, then `ollama pull qwen3.5:9b`.
- **ASU Voyager credentials** (only for the Voyager System C runs): create a `.env` file at the repo root with `VOYAGER_BASE_URL=...` and `VOYAGER_API_KEY=...`. It is gitignored. These are ASU-provided and are not part of this repository.

## Local setup: files that are not in Git
A fresh clone is missing the files below. Everything else (code, tests, every script, all results and raw model outputs, Dataset C and the gold cases) is tracked.
After restoring, check the environment with `cd steelagent && python -m pytest` (34 tests, needs the Shapes Database) and `cd agent && python -m pytest` (132 tests).

| What | Where | Why it is not in Git | How to restore or regenerate |
|---|---|---|---|
| ASU Voyager credentials | `.env` at the repo root (two lines: `VOYAGER_BASE_URL=...`, `VOYAGER_API_KEY=...`) | secret | no copy exists in the repo; get the key and URL from your ASU Voyager account. Needed only for Voyager model runs |
| Python environment | `.venv/` | environment | `uv venv --python 3.14 .venv`, then `uv pip install --python .venv/Scripts/python -r requirements.txt` (versions are pinned) |
| AISC Shapes Database v16.0 | `steelagent/data/aisc-shapes-database-v16_0.xlsx` (underscore in the name) | AISC copyright | free download from aisc.org (link under "Data sources"). Needed by the solver, every test, Dataset B and every evaluation |
| AISC Design Examples v16.0 and Design Tables | `references/design-examples/P901-23W.pdf` (Design Examples, 1,054 pages) and `P902-23W.pdf` (Design Tables) | AISC copyright | free "Companion to the AISC Steel Construction Manual v16.0" downloads from aisc.org. Needed by `eval/check_dataset_c_vs_design_examples.py` and the pending errata check |
| AISC Manual table excerpts | `references/aisc-sample-tables/` (26 PDFs) | AISC copyright | your own copy of the 16th Edition Manual; the original delivery is `aisc-sample-tables.zip` in the repo root. Needed only to re-run `steelagent/validation/run_all.py` |
| Sponsor's teaching modules | `references/teaching-modules/` (Beams, Combined Forces, Compression, Tension) | copyright | from the sponsor; the originals are `beams.zip`, `combined-forces.zip`, `compression.zip`, `tension.zip` in the repo root. Needed later for the provision index |
| Original delivery files | repo root: `*.zip` (including `files.zip`, which holds the original solver v0 archive; `steelagent/steelagent/` is byte-identical to it) and `aisc-shapes-database-v16.0.xlsx` (the Shapes Database under its original download name) | ignored by `.gitignore` | not in Git and not regenerable; keep them, or re-obtain the AISC files and ask the sponsor again |
| Dataset B | `datasets/B_synthetic/B_compression_cases.parquet`, `B_compression_rows.parquet`, `B_flexure_cases.parquet`, `B_flexure_rows.parquet` | large | `python ml/dataset_b.py --members compression flexure --n 10000 --n-ood 2000` (seed 573, about 30 s). Counts to compare with are in `results/dataset_b_20261112T001016Z/manifest.json`; byte-identical regeneration has not been checked. Needed by `ml/system_b_baseline.py` |
| Per-case validation files | `results/validation_*/validate_*.txt`, `results/validation_*/*_results.csv`, `steelagent/validation/*_results.csv` | they embed AISC table values | `python steelagent/validation/run_all.py` (needs the Shapes Database, `references/aisc-sample-tables/` and poppler). The committed `validation_summary.json` holds the statistics |
| poppler `pdftotext` 26.09.0 | on PATH or `scoop/apps/poppler` | external tool | `scoop install poppler` (the xpdf build bundled with Git for Windows is rejected on purpose) |
| Ollama and the local model | `qwen3.5:9b` (digest 56671c2ab938 when pulled) | external tool and weights | `scoop install ollama`, then `ollama pull qwen3.5:9b`. Needed only for local runs and the LoRA base |
| Two git backup bundles | one folder above the repo: `CSE573-steel-agent-pre-scrub.bundle`, `CSE573-steel-agent-pre-redact.bundle` | outside the repo on purpose | **not regenerable.** They hold the history before the scrub (AISC table rows) and before the redaction (personal information). Never push or commit them; delete them when you no longer need an undo |
| Caches | `.pytest_cache/`, `__pycache__/` | caches | nothing to restore |

Not in this repository and not recoverable from it: the presentation deck (built in a separate Claude chat) and the student's own hand calculations and notes; keep your own copies.

## Data sources
| Data | Source | In this repo? |
|---|---|---|
| Dataset A: W-shape properties (289 shapes) | [AISC Shapes Database v16.0](https://www.aisc.org/aisc/publications/steel-construction-manual/aisc-shapes-database-v160/), free download from aisc.org | no: download it yourself |
| Dataset C: independent benchmark | [AISC Design Examples v16.0](https://www.aisc.org/university-programs/educators/teaching-aids/ta-steel-construction-manual-design-examples-v160/) (free from aisc.org; the full set is at aisc.org/designexamples). We store only the problem parameters (restated in our own words) and the published numeric answers for 13 problems | yes: `datasets/C_benchmark/*.json` |
| AISC Manual table excerpts used to validate the solver | your own copy of the 16th Edition Steel Construction Manual, as PDFs in `references/aisc-sample-tables/` | no: copyrighted |
| Instructor teaching modules | provided to the course | no |
| Dataset B: synthetic cases labeled by the solver | generated by `ml/dataset_b.py` (fixed seed 573) | no: regenerate (about 30 s) |
| Dataset D: natural-language problems (human-written test split first) | written by people with `datasets/D_instructions/human_test/intake_template.csv`; built by `eval/build_dataset_d_human.py` | kit only, no items yet |

## Reproducing each result
Run from the repository root unless noted. Timestamped outputs go to `results/`.

| Result | Command | Needs |
|---|---|---|
| Test suite (34 tests) | `cd steelagent && python -m pytest` | Shapes Database |
| Design Example checks, 9 strength + 4 selection | `python steelagent/validation/dataset_c_pilot.py` | Shapes Database |
| Solver vs Manual Tables 4-1a, 3-2, 4-14 (1,902 comparisons) | `python steelagent/validation/run_all.py`, then `python eval/summarize_validation.py results/validation_<timestamp>` | Shapes Database, `references/aisc-sample-tables/`, poppler |
| Dataset B (12,000 cases per member, 289 sections each) | `python ml/dataset_b.py --members compression flexure --n 10000 --n-ood 2000` | Shapes Database |
| System B baseline: metrics, shortlist, figure | `python ml/system_b_baseline.py` | Dataset B |
| System C, local | `ollama serve`, then `python eval/system_c_pilot.py run --backend ollama --model qwen3.5:9b --repeats 3` | Ollama |
| System C, Voyager (1,500-token cap) | `python eval/system_c_pilot.py run --backend voyager --model qwen38-27b --repeats 3` (same for `gemma4-31b-it`) | `.env` credentials |
| System C, Voyager at another cap | `python eval/system_c_run_cap.py --max-tokens 4000 --backend voyager --model gemma4-31b-it --repeats 3 --run-dir results/<new folder>` | `.env` credentials |
| Score a System C run, compare models, both caps | `python eval/system_c_pilot.py score --run-dir <run>`; `python eval/system_c_pilot.py compare --run "label=<run>" ...`; `python eval/system_c_cap_comparison.py --run "model\|cap\|<run>" ...` | scored runs |
| Hand-check sheet for stated limit states | `python eval/system_c_review_sheet_caps.py --out results/system_c_review_sheet.csv --run "model\|cap\|<run>" ...` | scored runs |
| Backup-slide facts (provisions, System B metrics) | `python eval/make_backup_slide_facts.py` | the saved results above |
| First agent slice: run, score, independent check | `python eval/first_slice_eval.py run --model gemma4-31b-it --repeats 3 --run-dir results/first_slice_<ts>` (same for `qwen38-27b`), then `... score --run-dir <dir>` and `python eval/verify_first_slice.py --run-dir <dir>` | `.env` credentials for `run` |
| Dataset C vs the Design Examples PDF | `python eval/check_dataset_c_vs_design_examples.py` | `references/design-examples/P901-23W.pdf`, poppler |
| Gold DesignCases, human-test split | `python eval/make_gold_design_cases.py`; `python eval/build_dataset_d_human.py` (reads `datasets/D_instructions/human_test/intake_*.csv`) | Shapes Database |
| Pre-push audit (forbidden files, key, personal strings, copied reference lines) | `python eval/pre_push_audit.py` | git, optional `references/` and poppler |

Notes:
- LLM outputs from Voyager are not deterministic even at temperature 0, so a rerun will not reproduce the saved System C numbers exactly. The saved raw outputs in `results/system_c_pilot_*/raw/` are what the reported numbers were computed from. Re-scoring them is deterministic.
- The System C scorer (`eval/system_c_pilot.py`) is frozen; every run's `summary.json` records its sha256 so you can check which version scored it.
- `steelagent/validation/rescore_shipped_csv.py` needs the per-case CSVs that `validate_*.py` write into `steelagent/validation/` when `STEELAGENT_OUT` is unset; those CSVs hold AISC table values and are gitignored.

## Limitations
- **Solver scope.** Not implemented: E4 torsional / flexural-torsional buckling (assumed not to govern), F4/F5 noncompact and slender webs (no shape in the database needs them), block shear and connections, Chapter H combined forces, ASD, stiffened webs, other shapes and steel grades. Deflection is checked only as a minimum Ix. Effective lengths and Cb are inputs.
- **Validation breadth.** The E7 slender-element path is checked against the W14 slender shapes in the Manual excerpt and the Design Examples only, while 101 of the 289 shapes have slender webs in compression.
- **System B** is trained and tested on synthetic data whose demands are built from a section's own capacity; it says little about real design problems.
- **System C** is a pilot on 13 problems with 3 repeats per model; counts are small and outputs vary between repeats. Many answers depend on the model recalling section properties from memory.
- No license has been chosen yet.

## Copyright
The AISC Steel Construction Manual, its tables, the AISC Design Examples, the AISC Shapes Database, and the ANSI/AISC 360-22 Specification are copyrighted by the American Institute of Steel Construction. This repository **does not contain or redistribute them**: `references/`, all PDFs, the AISC Excel database, and the per-case validation files that embed Manual table values are excluded by `.gitignore`. The repository holds our own code, our own restatement of 13 problem parameters with their published numeric answers (used as an evaluation benchmark), and summary statistics of how closely our code agrees with the published values. The Specification is cited by section and equation number only. This project is not affiliated with or endorsed by AISC. Run your own copy of the AISC material for anything beyond what is stored here.

## How this was built
Development used an AI coding assistant (Claude Code) working in this repository under the rules in `CLAUDE.md`. All reported results are produced by scripts in this repo and saved in `results/` with timestamps; each experiment folder records the package versions, and the git hash and whether the working tree was clean (`meta.json`). The assistant does not compute any design value that appears in a result: those come from `steelagent/`.
