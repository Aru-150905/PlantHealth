# PlantHealth — plant stress monitoring platform

[![ci](https://github.com/Aru-150905/PlantHealth/actions/workflows/ci.yml/badge.svg)](https://github.com/Aru-150905/PlantHealth/actions/workflows/ci.yml)

A full-stack plant stress monitoring platform: synthetic leaf-electrophysiology data, an
ML pipeline that classifies plant state (healthy / drought / heat / salinity) with a
calibrated confidence score, and a web app forked between a farmer-facing field view and a
lab-facing research view, built around the **sentinel** concept — one instrumented plant's
reading extrapolated, with decaying confidence, to its uninstrumented neighbours.

**All shipped data is synthetic.** See [`backend/data/README.md`](backend/data/README.md) for exactly what's modeled,
what's invented, and why no real public dataset could be used instead. Every synthetic
record/response/UI view is labelled as such — look for `is_synthetic` / the demo-data banner.

## What it does

- **Farmer view:** a large plain-language verdict, a field map whose confidence fades with
  distance from the sensor plant, 24h/7d trends, and advice. Available in Hindi and English,
  with a 3D plant and guide characters that can read aloud.
- **Lab view:** waveform and frequency viewer, feature table, SHAP explanations, CSV export,
  ground-truth upload, and a panel that flags when the chamber may be driving the predictions.
- **Admin dashboard:** model registry, usage by tenant, device health, and prediction volume.
- **Accounts:** JWT login, isolated tenants, and Basic / Premium / Pro limits enforced on the
  server.

## Results

Measured on **synthetic data**, so these show that the pipeline works, not how it would do on
real plants.

| Test (30-minute windows) | Accuracy |
|---|---|
| Leave-one-plant-out: the model never saw the test plant | **81.1%** |
| Random split: inflated, because the same plant is on both sides | 89.2% |
| Leave-one-plant-out, electrical signal only | 61.1% |

Temperature and humidity features account for 20 of those 81.1 points, and some of that is
probably the simulated growth chamber rather than the plant. The
[ML README](backend/ml/README.md) covers this, the calibration, and the baseline comparison.

## What's simulated or missing

- There is no real sensor connection; every live signal is a labelled synthetic demo.
- Alert delivery and the water/fertiliser controls are simulated.
- The model hasn't been trained on real recordings. A loader for them is ready; see
  ["Loading real data"](backend/data/README.md).

## Repo layout

```
backend/
  api/      FastAPI app: auth, tenants, tiers, predictions, admin
  ml/       feature extraction, training, leave-one-plant-out validation, SHAP, calibration
  data/     synthetic.py (generator) + generated/ (gitignored output) + README (the science)
  tests/
frontend/   React + Vite + Tailwind + Recharts, role-forked UI
docs/       design doc and implementation plan for the farmer-friendly redesign
notebooks/  exploratory / sanity-check notebooks
```

More detail: [API](backend/api/README.md) · [ML](backend/ml/README.md) ·
[Data](backend/data/README.md) · [Frontend](frontend/README.md)

## Setup

Requires Python 3.12 (for xgboost/shap wheel compatibility) and Node 22+.

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**macOS troubleshooting:** XGBoost needs the OpenMP runtime (`libomp.dylib`), which isn't
bundled in the PyPI wheel. Normally `brew install libomp` fixes this. If Homebrew can't
fetch a bottle for your macOS version (older macOS, no bottle built), the `llvm-openmp`
package on conda-forge contains the same library: copy its `lib/libomp.dylib` to
`/opt/homebrew/opt/libomp/lib/` (Apple silicon).

### Run everything with one command

Once the venv above is created (and `pip install -r requirements.txt` has run):

```bash
./run.sh
```

Generates the synthetic dataset and trains the model if they don't exist yet (first run
only — several minutes), seeds demo tenants, and starts both the API
(`http://127.0.0.1:8000/docs`) and the frontend (`http://localhost:5173`) together. Ctrl+C
stops both. Demo logins: `basic@demo.planthealth` / `premium@demo.planthealth` /
`pro@demo.planthealth` / `both@demo.planthealth`, password `demo-password-123` for all.

The sections below run each piece individually — useful when iterating on one layer, or to
understand what `run.sh` is actually doing.

### Generate the demo dataset

```bash
python data/synthetic.py --plants-per-class 8 --duration-days 3 --fs-hz 10 --seed 42
```

### Sanity-check notebook

```bash
jupyter nbconvert --to notebook --execute --inplace notebooks/01_synthetic_data_sanity_check.ipynb
# or open it normally in Jupyter/VS Code to explore interactively
```

### Train the ML pipeline

```bash
cd backend && source .venv/bin/activate
python ml/train.py --data-dir data/generated
```

Prints the full honest report (leave-one-plant-out vs. inflated random-split, the
MiniRocket-like comparison, the confound ablation, calibration) and writes
`ml/models/` (deployable artifacts, gitignored) + `ml/reports/` (metrics + plots, tracked).
See `backend/ml/README.md`.

### Run the API

```bash
cd backend && source .venv/bin/activate
python -m api.seed          # demo tenants on every tier — prints logins, safe to re-run
uvicorn api.main:app --reload
```

Docs at `http://127.0.0.1:8000/docs`. Run the 78 backend tests with
`python -m pytest tests/ -v`. Train the model first: without it, the prediction tests fail
with a 503. See `backend/api/README.md`.

### Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Opens at `http://localhost:5173` (needs the API running — see above). Demo logins:
`basic@demo.planthealth` / `premium@demo.planthealth` / `pro@demo.planthealth` /
`both@demo.planthealth`, password `demo-password-123` for all. See `frontend/README.md`.
