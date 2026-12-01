"""The demo-recording cache: slimmed to the columns callers read, and pre-warmable at
startup so the first page load after a restart isn't slow."""

import numpy as np


def test_recording_is_slim_and_warm_up_fills_cache(client):
    from api.ml_runtime import runtime

    runtime._recording_cache.clear()
    runtime.warm_up(["warm-a", "warm-b"])
    assert set(runtime._recording_cache) == {"warm-a:10.0", "warm-b:10.0"}

    df = runtime.demo_recording_for_plant("warm-a")
    assert df is runtime._recording_cache["warm-a:10.0"]  # served from cache, not regenerated
    assert list(df.columns) == ["timestamp_s", "potential_mv", "air_temp_c", "humidity_pct", "leaf_temp_c"]
    assert df["timestamp_s"].dtype == np.float64
    assert all(df[c].dtype == np.float32 for c in df.columns[1:])

    signal = runtime.raw_signal_for_plant("warm-a", duration_minutes=1, offset_minutes=0)
    # shortest float32 repr survives to JSON — no widened-float64 noise digits
    assert all(len(repr(v)) <= 16 for v in signal["potential_mv"])
    runtime._recording_cache.clear()
