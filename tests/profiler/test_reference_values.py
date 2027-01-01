"""The values of four drawn movies, stored: no later change may move them unseen.

``reference_values.json`` holds, for one movie of each condition of :mod:`drawn_movies`, what the
copied method gives (mean velocity and reliability at the central time point) and every feature of
the field. Write it again only when a change of values is intended and explained:
``python tests/profiler/test_reference_values.py``.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]

from opticalflow3d_profiler.config import FeatureSettings, FlowParameters  # noqa: E402
from opticalflow3d_profiler.feature_dictionary import frame_dictionary  # noqa: E402
from opticalflow3d_profiler.flow_backend import flow_window, upstream_identity  # noqa: E402
from opticalflow3d_profiler.flow_features import frame_features  # noqa: E402
from opticalflow3d_profiler.synthetic import render  # noqa: E402
from opticalflow3d_profiler.temporal_features import aggregate_fov  # noqa: E402
from opticalflow3d_profiler.validation import output_frame_map, resolve_flow_mode  # noqa: E402

import drawn_movies  # noqa: E402

STORED = HERE / "reference_values.json"
RELATIVE, ABSOLUTE = 1e-9, 1e-12
CASES = [(name, c) for name, drawn in drawn_movies.SETS.items() for c in drawn.velocities]
FEATURES = FeatureSettings(reliability_value=50.0, region_size_px=32, min_region_voxels=50)
INTENSITY_LIMIT = 300.0


def measured(name: str, condition: str) -> dict[str, object]:
    """Measure one drawn movie from its pixels, as the program does."""
    calibration = drawn_movies.SETS[name].calibration
    stack = render(drawn_movies.movie(name, condition))
    flow = resolve_flow_mode(FlowParameters(), calibration)
    half = flow.half_window
    frames, components = [], {}
    for t in output_frame_map(stack.shape[0], flow):
        result, brightness = flow_window(stack[t - half : t + half + 1], flow)
        bright = stack[t] > INTENSITY_LIMIT
        row = frame_features(result, bright, None, calibration, FEATURES)
        row.put("qc_brightness_change_per_frame", brightness["brightness_change_per_frame"])
        frames.append(row.values)
        if t == stack.shape[0] // 2:
            components = {k: float(np.mean(v[bright])) for k, v in result.items()}
    features, _ = aggregate_fov(frames, frame_dictionary("xy"))
    return {
        "movie_sha256": hashlib.sha256(stack.tobytes()).hexdigest(),
        "calculated": flow.mode,
        "mean_in_bright_voxels": components,
        "features": {k: None if math.isnan(v) else v for k, v in features.items()},
    }


@pytest.fixture(scope="module", params=CASES, ids="-".join)
def case(request):
    name, condition = request.param
    stored = json.loads(STORED.read_text(encoding="utf-8"))
    return name, condition, measured(name, condition), stored[f"{name}/{condition}"]


def test_the_values_are_the_stored_ones(case):
    _, _, found, stored = case
    assert found["movie_sha256"] == stored["movie_sha256"], "the drawn movie itself changed"
    assert found["calculated"] == stored["calculated"]
    for part in ("mean_in_bright_voxels", "features"):
        assert found[part] == pytest.approx(stored[part], rel=RELATIVE, abs=ABSOLUTE), part


def test_the_stored_values_agree_with_the_true_movement(case):
    """The known limits of the method: 2D is near the true speed, 3D is lower and only compares."""
    name, condition, _, stored = case
    drawn = drawn_movies.SETS[name]
    vz, vy, vx = drawn.velocities[condition]
    features = stored["features"]
    to_um = drawn.pixel_um / drawn.interval_min
    share = features["speed_xy_median"] / (math.hypot(vx, vy) * to_um)
    low, high = {"xy_per_slice": (0.90, 1.0), "xyz": (0.65, 0.80)}[stored["calculated"]]
    assert low < share < high
    off = features["xy_dominant_direction_deg"] - math.degrees(math.atan2(vy, vx))
    assert abs(off) < 5
    assert features["coherence_xy_global"] > 0.9
    if name == "deep":  # depth: only its sign and rough size are trusted (experimental)
        true = vz * drawn.slice_um / drawn.interval_min
        assert features["vz_mean"] == pytest.approx(true, abs=0.05 if vz == 0 else 0.35 * true)


def test_another_copied_method_would_be_noticed(monkeypatch):
    """The reference is for the copied file as published: its checksum is checked every run."""
    from opticalflow3d_profiler import flow_backend

    upstream_identity()
    monkeypatch.setattr(flow_backend, "UPSTREAM_FILE_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="modified"):
        upstream_identity()


def test_a_small_change_of_the_smoothing_is_noticed():
    """The limits are tight: 0.1 % more smoothing already changes the stored values."""
    name, condition = CASES[0]
    stack = render(drawn_movies.movie(name, condition))[:7]
    base = FlowParameters(mode="xy_per_slice")
    a, _ = flow_window(stack, base)
    b, _ = flow_window(stack, replace(base, xyz_sig=3.003))
    bright = stack[3] > INTENSITY_LIMIT
    assert np.mean(a["vy"][bright]) != pytest.approx(np.mean(b["vy"][bright]), rel=RELATIVE)


if __name__ == "__main__":
    values = {"/".join(c): measured(*c) for c in CASES}
    STORED.write_text(json.dumps(values, indent=1) + "\n", encoding="utf-8", newline="\n")
