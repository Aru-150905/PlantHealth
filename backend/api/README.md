# API

FastAPI backend: auth, multi-tenant accounts, server-side tier enforcement, predictions
(backed by the step-2 ML pipeline), and a live-streaming WebSocket. The role fork's actual
onboarding flows (section 5) land in step 4 — this step lays the auth/tenant/tier/role-field
foundation they build on.

## Run it

```bash
cd backend && source .venv/bin/activate
python -m api.seed          # creates demo tenants on each tier (see below) — safe to re-run
uvicorn api.main:app --reload
```

Docs at `http://127.0.0.1:8000/docs`. The seed script prints 5 demo logins (one per tier,
one dual-role, one platform admin), all with password `demo-password-123`.

## Structure

- `models.py` — SQLAlchemy ORM: `Tenant` (name, tier, role, suspended), `User` (belongs to a
  tenant; `is_admin` for the section-10 dashboard), `Device` (a sentinel unit), `Plant` (a
  sentinel-centered unit — `covered_count` is the neighbour-block size for farmers, normally
  1 for a lab's individually-tracked plant), `Prediction` (one model call's full result,
  stored un-gated; what callers receive is the *tier-shaped view* of this row).
- `tiers.py` — **the single source of truth for section 9's table.** `TIER_LIMITS` encodes
  every row; `check_device_limit` / `check_plants_covered_limit` enforce the counts server-
  side (403 + an upgrade-pitch message, not a silent UI-only block); `shape_prediction`
  gates every field a prediction response can carry (which-of-4-states, confidence detail,
  SHAP availability, diagnosis/remedy, raw export) by tier. No router re-implements this
  logic locally — they all call into this module.
- `ml_runtime.py` — loads `backend/ml/models/` once, turns a raw window (or, if none is
  supplied, a deterministic-per-plant synthetic demo window) into a calibrated prediction.
  `model_version` is a hash of the model file, so the admin model registry (step 7) can tell
  which tenants are on which version without a separate version-bump ritual.
- `sentinel.py` — the confidence-decay model behind the farmer field map (section 4):
  concentric rings around the sentinel, confidence strictly decreasing per ring, a floor
  below which a cell becomes "unknown" rather than a false guess.
- `routers/` — `auth` (register/login/me), `tenants` (tier-limits readout, role/onboarding
  setting, the confound panel, the Pro-only calibration curve), `devices`/`plants`
  (tier-enforced CRUD), `predict` (the gated prediction endpoint), `field` (the sentinel
  field map + 24h/7d trend), `lab` (signal/features/SHAP/CSV export — section 7), `admin`
  (section 10: all tenants + usage, device fleet health, model registry, prediction volume,
  cross-tenant device artefact-flagging), `alerts` (section 9's alerts row — tier-gated
  preference storage, delivery stubbed/simulated), `ws` (live streaming).
- `seed.py` — per section 11: demo tenants on every tier with plausible devices/plants.

## Tier enforcement, concretely

Every limit in section 9's table has at least one test in `backend/tests/test_tier_enforcement.py`
that hits it over the actual HTTP API — not a unit test of `tiers.py` in isolation. Run:

```bash
cd backend && source .venv/bin/activate && python -m pytest tests/ -v
```

## What's NOT built

- Real device ingestion — `/ws/stream` and `/plants/{id}/predict` without a body both serve
  a **synthetic** demo signal (always `is_synthetic=true`); there is no real hardware
  connection in this project, so there's nothing to wire a "real" path to yet.
- Real alert delivery (email/webhook). Preferences and test sends work, but nothing is
  actually sent.

## Auth notes

JWT bearer tokens, `bcrypt` for password hashing (not `passlib`, whose
bcrypt backend breaks with bcrypt 4.1 and later). `PLANTHEALTH_SECRET_KEY`
has an insecure dev default so the app runs with zero config per the brief's "everything
runs locally with one command" — override it before any real deployment. No migration tool;
local schema changes mean deleting `plant_health.db` and re-seeding.
