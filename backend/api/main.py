from __future__ import annotations

import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import models  # noqa: F401 — registers ORM models on Base before create_all
from .config import settings
from .db import Base, SessionLocal, engine
from .ml_runtime import runtime
from .routers import actuators, admin, alerts, auth, devices, field, lab, plants, predict, tenants, ws


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    if settings.warm_demo_recordings:
        with SessionLocal() as db:
            plant_ids = [pid for (pid,) in db.query(models.Plant.id).all()]
        # Daemon thread: startup isn't blocked, and requests that arrive mid-warm-up just
        # wait on (or generate) that one plant's recording — see demo_recording_for_plant.
        threading.Thread(target=runtime.warm_up, args=(plant_ids,), name="warm-demo-recordings", daemon=True).start()
    yield


app = FastAPI(
    title="PlantHealth API",
    description=(
        "Plant stress monitoring platform API. All shipped data/models are trained on "
        "SYNTHETIC data — see backend/data/README.md and backend/ml/README.md. Every "
        "prediction response carries is_synthetic."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],  # Vite dev server (step 5+)
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"status": "ok", "note": "all data/models served by this API are synthetic unless noted otherwise"}


app.include_router(auth.router)
app.include_router(tenants.router)
app.include_router(devices.router)
app.include_router(plants.router)
app.include_router(predict.router)
app.include_router(field.router)
app.include_router(lab.router)
app.include_router(lab.assay_router)
app.include_router(admin.router)
app.include_router(alerts.router)
app.include_router(ws.router)
app.include_router(actuators.router)
