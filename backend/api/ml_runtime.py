"""
ML runtime — loads the trained artifacts from backend/ml/train.py once and serves
predictions. The only place in the API that touches the model directly; every router
goes through predict_window() / demo_window_for_plant() below.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

BACKEND_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BACKEND_DIR / "ml"))
sys.path.insert(0, str(BACKEND_DIR / "data"))

from explain import top_features_for_prediction  # noqa: E402
from features import _signal_features  # noqa: E402
from synthetic import CLASS_LABELS, HardwareConfig, PlantRecordingConfig, generate_plant_recording  # noqa: E402

from .config import settings


class ModelNotTrainedError(RuntimeError):
    pass


# Every demo window — /predict's "now" reading, /trend's day AND week views — is sliced
# from one canonical-length recording per plant (cached below), not regenerated per call at
# whatever duration that call happens to need. backend/data/synthetic.py's event generation
# (Poisson draws, movement artefacts) consumes its RNG stream in an order that depends on
# the TOTAL duration requested, so the same seed at duration_days=0.02 (a single window) vs
# 1.0 vs 7.0 diverges almost immediately — two calls for "the same plant, right now" would
# otherwise show different classes/confidences depending only on which endpoint asked.
# 7.5 days safely covers the 7-day trend view plus a window-length buffer regardless of the
# trained model's window_minutes.
DEMO_HISTORY_DAYS = 7.5

_SENSOR_COLUMNS = ("potential_mv", "air_temp_c", "humidity_pct", "leaf_temp_c")

# uvicorn's logger, so warm-up progress shows in the run.sh console (the root logger
# is left at WARNING by uvicorn's default config).
log = logging.getLogger("uvicorn.error")


class MLRuntime:
    def __init__(self, models_dir: Path):
        self.models_dir = models_dir
        self._loaded = False
        self._recording_cache: dict[str, "pd.DataFrame"] = {}
        self._cache_locks: dict[str, threading.Lock] = {}
        self._cache_locks_guard = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        required = ["xgboost_model.joblib", "calibrator.joblib", "label_encoder.joblib", "metadata.json"]
        missing = [f for f in required if not (self.models_dir / f).exists()]
        if missing:
            raise ModelNotTrainedError(
                f"Model artifacts missing from {self.models_dir}: {missing}. "
                f"Run: cd backend && python ml/train.py --data-dir data/generated"
            )
        self.model = joblib.load(self.models_dir / "xgboost_model.joblib")
        self.calibrator = joblib.load(self.models_dir / "calibrator.joblib")
        self.label_encoder = joblib.load(self.models_dir / "label_encoder.joblib")
        with open(self.models_dir / "metadata.json") as f:
            self.metadata = json.load(f)
        self.feature_columns: list[str] = self.metadata["feature_columns"]
        self.window_minutes: float = self.metadata["window_minutes"]
        self.model_version = hashlib.sha256(
            (self.models_dir / "xgboost_model.joblib").read_bytes()
        ).hexdigest()[:12]
        self._loaded = True

    def features_dict_for_window(
        self, potential_mv: list[float], air_temp_c: list[float], humidity_pct: list[float], leaf_temp_c: list[float],
    ) -> dict[str, float]:
        """The raw feature dict (unordered, human-readable keys) for the lab view's feature
        table and the confound panel — as opposed to _window_to_feature_row's ordered numpy
        array, which is what the model actually consumes. Same underlying computation
        (backend/ml/features.py), different shape for a different consumer."""
        self._ensure_loaded()
        row = _signal_features(np.asarray(potential_mv))
        row["env_air_temp_mean_c"] = float(np.mean(air_temp_c))
        row["env_air_temp_std_c"] = float(np.std(air_temp_c))
        row["env_humidity_mean_pct"] = float(np.mean(humidity_pct))
        row["env_leaf_temp_mean_c"] = float(np.mean(leaf_temp_c))
        return row

    def _window_to_feature_row(
        self, potential_mv: np.ndarray, air_temp_c: np.ndarray, humidity_pct: np.ndarray, leaf_temp_c: np.ndarray,
    ) -> pd.DataFrame:
        row = _signal_features(potential_mv)
        row["env_air_temp_mean_c"] = float(air_temp_c.mean())
        row["env_air_temp_std_c"] = float(air_temp_c.std())
        row["env_humidity_mean_pct"] = float(humidity_pct.mean())
        row["env_leaf_temp_mean_c"] = float(leaf_temp_c.mean())
        df = pd.DataFrame([row])
        return df[self.feature_columns]  # exact training column order

    def predict_window(
        self, potential_mv: list[float], air_temp_c: list[float], humidity_pct: list[float], leaf_temp_c: list[float],
    ) -> tuple[str, bool, dict[str, float]]:
        self._ensure_loaded()
        X = self._window_to_feature_row(
            np.asarray(potential_mv), np.asarray(air_temp_c), np.asarray(humidity_pct), np.asarray(leaf_temp_c),
        )
        raw_proba = self.model.predict_proba(X.to_numpy())
        calibrated = self.calibrator.transform(raw_proba)[0]
        class_idx = int(np.argmax(calibrated))
        class_label = self.label_encoder.classes_[class_idx]
        proba = {label: float(p) for label, p in zip(self.label_encoder.classes_, calibrated)}
        return class_label, class_label != "healthy", proba

    def explain_window(
        self, potential_mv: list[float], air_temp_c: list[float], humidity_pct: list[float], leaf_temp_c: list[float], k: int = 5,
    ) -> list[dict]:
        """SHAP top-k features for this window's prediction — section 3's explainability
        requirement, surfaced in the lab view's SHAP panel (Pro tier only, section 9) and
        used by explain_prediction_plain() for the farmer's one-line 'why'. The explainer
        is built once per process (TreeExplainer parses the whole tree ensemble) and reused,
        not rebuilt per call."""
        self._ensure_loaded()
        if not hasattr(self, "_shap_explainer"):
            import shap
            self._shap_explainer = shap.TreeExplainer(self.model)
        X = self._window_to_feature_row(
            np.asarray(potential_mv), np.asarray(air_temp_c), np.asarray(humidity_pct), np.asarray(leaf_temp_c),
        )
        raw_proba = self.model.predict_proba(X.to_numpy())
        class_idx = int(np.argmax(self.calibrator.transform(raw_proba)[0]))
        shap_values = self._shap_explainer(X)
        return top_features_for_prediction(shap_values, row_idx=0, class_idx=class_idx, k=k)

    @staticmethod
    def demo_class_for_plant(plant_id: str) -> str:
        """Deterministic-per-plant class assignment (round-robin by plant_id hash) — the
        single source of truth so /predict and /trend agree on what class a given demo
        plant is, rather than each re-deriving it and risking drift."""
        seed = int(hashlib.sha256(plant_id.encode()).hexdigest(), 16) % (2**31)
        return CLASS_LABELS[seed % len(CLASS_LABELS)]

    def demo_recording_for_plant(self, plant_id: str, fs_hz: float = 10.0) -> "pd.DataFrame":
        """The one canonical-length (DEMO_HISTORY_DAYS) synthetic recording for this plant,
        generated once and cached — every demo window (predict's 'now', trend's day/week
        views) slices from this same array so they agree with each other. See
        DEMO_HISTORY_DAYS's docstring for why regenerating per-call at different durations
        would silently disagree."""
        self._ensure_loaded()
        cache_key = f"{plant_id}:{fs_hz}"
        if cache_key in self._recording_cache:
            return self._recording_cache[cache_key]
        # One lock per key: the startup warm-up thread and a request for the same plant
        # must not both spend ~1.4 s generating it.
        with self._cache_locks_guard:
            key_lock = self._cache_locks.setdefault(cache_key, threading.Lock())
        with key_lock:
            if cache_key in self._recording_cache:
                return self._recording_cache[cache_key]
            seed = int(hashlib.sha256(plant_id.encode()).hexdigest(), 16) % (2**31)
            class_label = self.demo_class_for_plant(plant_id)
            cfg = PlantRecordingConfig(
                plant_id=plant_id, class_label=class_label,  # type: ignore[arg-type]
                duration_days=DEMO_HISTORY_DAYS, seed=seed, hardware=HardwareConfig(fs_hz=fs_hz),
            )
            full = generate_plant_recording(cfg)
            # Keep only the columns callers read. The full frame is ~500 MB per plant
            # (constant string columns repeated on 6.5M rows); 17 seeded plants would fill
            # an 8 GB machine. Sensor channels go to float32 (~104 MB per plant) — verified
            # to give identical predicted classes and probabilities for every seeded plant
            # at several trend offsets. timestamp_s is i/fs, so it stays exact as float64.
            df = pd.DataFrame({
                "timestamp_s": full["timestamp_s"].to_numpy(),
                **{c: full[c].to_numpy(dtype=np.float32) for c in _SENSOR_COLUMNS},
            })
            del full
            self._recording_cache[cache_key] = df
            return df

    def warm_up(self, plant_ids: list[str]) -> None:
        """Load the model and pre-generate every plant's demo recording, so the first page
        load after a (re)start doesn't pay ~1.4 s per plant. Called from a background thread
        at API startup; errors are logged, never raised, since requests regenerate lazily."""
        start = time.perf_counter()
        try:
            self._ensure_loaded()
            for plant_id in plant_ids:
                self.demo_recording_for_plant(plant_id)
        except ModelNotTrainedError as e:
            log.warning("Skipping demo-recording warm-up: %s", e)
            return
        except Exception:
            log.exception("Demo-recording warm-up failed; recordings will be generated on demand")
            return
        log.info("Warmed %d demo recordings in %.1fs", len(plant_ids), time.perf_counter() - start)

    def window_from_recording(self, df: "pd.DataFrame", end_offset_days: float, fs_hz: float) -> dict:
        """One window ending `end_offset_days` before the end of `df` (0 = the most recent
        window, i.e. 'now'). Used by both demo_window_for_plant (offset=0) and the trend
        endpoint (a range of offsets, so the trend reflects the SAME underlying physiology
        progression synthetic.py already models — e.g. drought's amplitude-shrink-over-days
        — rather than independently-drawn unrelated points."""
        window_n = int(self.window_minutes * 60 * fs_hz)
        end_n = len(df) - int(end_offset_days * 86400 * fs_hz)
        end_n = max(window_n, min(len(df), end_n))
        start_n = max(0, end_n - window_n)
        sliced = df.iloc[start_n:end_n]
        return {
            "potential_mv": sliced["potential_mv"].tolist(),
            "air_temp_c": sliced["air_temp_c"].tolist(),
            "humidity_pct": sliced["humidity_pct"].tolist(),
            "leaf_temp_c": sliced["leaf_temp_c"].tolist(),
        }

    def demo_window_for_plant(self, plant_id: str, fs_hz: float = 10.0) -> dict:
        """Deterministic-per-plant synthetic demo window — the most recent window ('now').
        Clearly for demo use only — see backend/data/README.md. Used when a caller doesn't
        supply raw signal arrays."""
        df = self.demo_recording_for_plant(plant_id, fs_hz)
        window = self.window_from_recording(df, end_offset_days=0.0, fs_hz=fs_hz)
        window["true_class_label"] = self.demo_class_for_plant(plant_id)  # demo-only, not tier-returned
        return window

    def raw_signal_for_plant(
        self, plant_id: str, duration_minutes: float, offset_minutes: float, fs_hz: float = 10.0, max_points: int = 4000,
    ) -> dict:
        """Raw samples for the lab view's waveform viewer (section 7) — 'pan' is
        `offset_minutes` (how far back the window's end sits from 'now'), 'zoom' is
        `duration_minutes` (how much time the window spans). Downsamples by simple striding
        above `max_points` so a multi-hour request doesn't ship hundreds of thousands of
        points to the browser — a visualization simplification (loses sub-stride detail,
        same honesty caveat as backend/data/README.md's fs/decimation notes), not applied
        when the window is already short enough to show at full resolution.
        """
        df = self.demo_recording_for_plant(plant_id, fs_hz)
        window_n = max(1, int(duration_minutes * 60 * fs_hz))
        end_n = len(df) - int(offset_minutes * 60 * fs_hz)
        end_n = max(window_n, min(len(df), end_n))
        start_n = max(0, end_n - window_n)
        sliced = df.iloc[start_n:end_n]

        stride = max(1, len(sliced) // max_points)
        sliced = sliced.iloc[::stride]
        return {
            "fs_hz": fs_hz / stride,
            "downsample_stride": stride,
            "timestamp_s": sliced["timestamp_s"].tolist(),
            # Shortest float32 repr ("12.345678"), not the widened float64
            # ("12.345678482055664") — this feeds the waveform viewer and the CSV export.
            **{c: sliced[c].to_numpy().astype(str).astype(np.float64).tolist() for c in _SENSOR_COLUMNS},
        }


runtime = MLRuntime(settings.ml_models_dir)
