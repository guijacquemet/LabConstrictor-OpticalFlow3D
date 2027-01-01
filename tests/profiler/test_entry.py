"""``run_folder``: a preprocessing run in, one table with one row for each field out."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import opticalflow3d_profiler
import pandas as pd
import pytest
import tifffile
from opticalflow3d_profiler import entry, entry_measure
from opticalflow3d_profiler.config import (
    Calibration,
    FeatureSettings,
    FlowParameters,
    ForegroundSpec,
)
from opticalflow3d_profiler.experiment import read_experiment_folder
from opticalflow3d_profiler.image_io import inspect_tiff
from opticalflow3d_profiler.pipeline import RunSettings, run_experiment
from opticalflow3d_profiler.results import create_run

import drawn_movies
from drawn_movies import SETS, movie, write_movie
from preprocessed import preprocess

SMALL = (8, 5, 64, 64)
BRIGHT = {"intensity_limit": 300, "area_size_px": 32}


@pytest.fixture(autouse=True)
def _installed(monkeypatch):
    """Give the source checkout of the tests the code identity an installed program has."""
    known = {"brick_id": entry.BRICK_ID, "version": "0", "libraries": {}, "uncertain": None}
    monkeypatch.setattr(entry, "brick_identity", lambda *_a, **_k: dict(known))


def write(root, name="thin", conditions=None, shape=SMALL, **options):
    """Write one small movie for each condition; return the experiment folder."""
    for condition in conditions or SETS[name].velocities:
        drawn = replace(movie(name, condition), shape=shape, n_nuclei=5)
        write_movie(root / condition / "day1" / "field1.tif", name, drawn, **options)
    return root


def write_flat(path, stack, step=10.0, size=(0.3, 0.3)):
    """Write the first slice of a drawn stack as an OME movie; ``size`` is pixel size X, Y."""
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = {"axes": "TYX", "TimeIncrement": step, "TimeIncrementUnit": "min"}
    for axis, value in zip("XY", size, strict=True):
        metadata |= {f"PhysicalSize{axis}": value, f"PhysicalSize{axis}Unit": "µm"}
    tifffile.imwrite(path, stack[:, 0], ome=True, metadata=metadata, photometric="minisblack")


def flat(condition="fast", n_t=8, **changes):
    """Return a small drawn movie without Z, as TZYX with one slice."""
    drawn = replace(movie("thin", condition), shape=(n_t, 1, 64, 64), n_nuclei=5, **changes)
    return drawn_movies.render(drawn)


def measure(run, **values):
    """Run with the settings of ``[entry]`` given by name."""
    return opticalflow3d_profiler.run_folder(run, settings={"entry": {**BRIGHT, **values}})


@pytest.fixture(scope="module")
def thin_run(tmp_path_factory):
    return preprocess(write(tmp_path_factory.mktemp("thin") / "movies"))


def test_the_defaults_are_those_of_the_calculation():
    defaults = {k: s.brick_default for k, s in entry.declaration().settings.items()}
    given = {k: v for k, v in defaults.items() if k != "entry.intensity_limit"}
    plan = entry_measure.plan({**given, "entry.channel_id": "DNA"})
    assert plan.flow == FlowParameters()
    expected = FeatureSettings(reliability_mode="percentile", reliability_value=90.0)
    assert plan.features == expected
    assert plan.foreground == ForegroundSpec()


@pytest.mark.parametrize("name", list(SETS))
def test_the_values_are_those_of_the_notebook(tmp_path, name):
    root = write(tmp_path / "movies", name)
    header = inspect_tiff(next(root.rglob("*.tif")))  # what the notebook fills in for the user
    result = measure(preprocess(root), depth_speed=name == "deep")
    new = pd.read_csv(result.output / "fields.csv")
    settings = RunSettings(
        "TZYX",
        header.calibration_suggestion,
        features=FeatureSettings(
            reliability_mode="percentile", reliability_value=90.0, region_size_px=32
        ),
        foreground=ForegroundSpec("threshold", 300),
    )
    run = create_run(tmp_path, "notebook")
    experiment = read_experiment_folder(tmp_path / "movies")
    run_experiment(experiment, settings, run, progress=lambda _line: None)
    old = pd.read_csv(run / "features" / "features_per_fov.csv")
    assert list(new["condition"]) == list(old["condition"]) == sorted(SETS[name].velocities)
    compared = 0
    for column in new.columns[7:-3]:
        key = column.rsplit("__", 1)[-1].removeprefix("experimental_").removesuffix("_um_per_min")
        source = next(c for c in old.columns if c in (key, f"Nuclei__{key}", f"Nuclei__{key[3:]}"))
        np.testing.assert_allclose(new[column], old[source], rtol=1e-12, err_msg=column)
        compared += 1
    assert compared == (11 if name == "deep" else 10)


def test_the_output_has_names_curve_settings_and_record(thin_run):
    result = measure(thin_run)
    fields = pd.read_csv(result.output / "fields.csv")
    assert list(fields["repeat_group"]) == ["day1", "day1"]
    assert "DNA__Foreground__speed_xy_median_um_per_min" in fields
    assert set(fields["qc_calculation"]) == {"2d"}
    curve = pd.read_csv(result.output / "fields_over_time.csv")
    assert list(curve["t"]) == [3, 4, 3, 4]  # 8 time points: the first and last 3 give no value
    assert list(curve["time_min"]) == [30, 40, 30, 40]
    speed = "DNA__Foreground__speed_xy_median_um_per_min"
    means = curve.groupby("condition")[speed].mean().to_numpy()
    np.testing.assert_allclose(fields[speed], means, rtol=1e-12)
    columns = json.loads((result.output / "columns.json").read_text(encoding="utf-8"))["columns"]
    assert {c["name"]: c["unit"] for c in columns}[speed] == "µm/min"
    assert result.record["brick"]["method"]["commit"].startswith("6b88604")
    assert list(result.record["execution"]["failed_images"]) == []

    again = measure(thin_run)
    assert again.reused
    same = opticalflow3d_profiler.run_folder(thin_run, settings=result.output)
    assert same.reused
    with pytest.raises(ValueError, match="ENTRY_OUTPUT_EXISTS"):
        measure(thin_run, smoothing_px=2.0)


def test_check_writes_nothing(tmp_path):
    run = preprocess(write(tmp_path / "movies"))
    before = sorted(p.name for p in tmp_path.iterdir())
    result = opticalflow3d_profiler.run_folder(run, check=True)
    assert not result.output.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_without_a_time_step_speeds_are_in_pixels_per_frame(tmp_path):
    run = preprocess(write(tmp_path / "movies", conditions=["fast"], time_step=False))
    with pytest.warns(UserWarning, match="no time step: speeds are in pixels per frame"):
        result = measure(run)
    fields = pd.read_csv(result.output / "fields.csv")
    speed = fields["DNA__Foreground__speed_xy_median_px_per_frame"]
    assert speed.item() == pytest.approx(0.8, rel=0.15)  # drawn at 0.8 pixels per frame
    assert not [c for c in fields if "um_per_min" in c]
    assert pd.read_csv(result.output / "fields_over_time.csv")["time_min"].isna().all()


def test_movies_with_and_without_a_time_step_are_refused_together(tmp_path):
    root = write(tmp_path / "movies", conditions=["fast"])
    run = preprocess(write(root, conditions=["slow"], time_step=False))
    with pytest.raises(entry_measure.CalibrationRefusedError, match=r"1 of 2 .*slow/day1"):
        measure(run)


def test_the_movie_without_a_time_step_is_named_when_none_has_a_slice_distance(tmp_path):
    for name in ("a", "b", "c"):
        stack = np.repeat(flat(), 2, axis=1)
        path = tmp_path / "movies" / name / "day1" / "field1.tif"
        path.parent.mkdir(parents=True)
        step = {} if name == "c" else {"finterval": 600.0, "tunit": "sec"}
        metadata = {"axes": "TZYX", "unit": "um", **step}
        tifffile.imwrite(path, stack, imagej=True, metadata=metadata, resolution=(1 / 0.3,) * 2)
    run = preprocess(tmp_path / "movies")
    with pytest.raises(entry_measure.CalibrationRefusedError, match=r"1 of 3 .*time step.*c/day1"):
        measure(run, calculation="2d")


def test_the_slice_distance_is_asked_for_only_by_the_depth_speed():
    known = Calibration(0.3, 0.3, 1.5, 10.0)
    sizes = {"a": known, "b": replace(known, pixel_size_z=None)}
    assert entry_measure._warnings(sizes, {}, {}, depth=False) == []
    with pytest.raises(entry_measure.CalibrationRefusedError, match="1 of 2 .*slices.*first: b"):
        entry_measure._warnings(sizes, {}, {}, depth=True)


def test_too_few_time_points(tmp_path):
    short = (6, *SMALL[1:])
    run = preprocess(write(tmp_path / "short", shape=short))
    with pytest.raises(ValueError, match="uses 7 time points, and the longest movie has 6"):
        measure(run)
    assert not list(tmp_path.glob("*__opticalflow3d_profiler"))

    root = write(tmp_path / "some", conditions=["fast"])
    run = preprocess(write(root, conditions=["slow"], shape=short))
    with pytest.warns(UserWarning, match="1 movie.* too short"):
        result = measure(run)
    assert list(pd.read_csv(result.output / "fields.csv")["condition"]) == ["fast"]
    failed = pd.read_csv(result.output / "failed_images.csv")
    assert failed["reason"].item() == "The movie has 6 time points; tSig=1.0 needs at least 7."
    assert list(result.record["execution"]["failed_images"]) == ["slow/day1/field1.tif"]


def test_movies_without_z_are_measured_in_2d(tmp_path):
    stack = drawn_movies.render(replace(movie("thin", "fast"), shape=(8, 1, 64, 64), n_nuclei=5))
    path = tmp_path / "movies" / "fast" / "day1" / "field1.tif"
    path.parent.mkdir(parents=True)
    metadata = {"axes": "TYX", "unit": "um", "finterval": 600.0, "tunit": "sec"}
    tifffile.imwrite(path, stack[:, 0], imagej=True, metadata=metadata, resolution=(1 / 0.3,) * 2)
    run = preprocess(tmp_path / "movies", stacks=False)
    fields = pd.read_csv(measure(run).output / "fields.csv")
    assert fields["qc_calculation"].item() == "2d"
    speed = fields["DNA__Foreground__speed_xy_median_um_per_min"].item()
    assert speed == pytest.approx(0.8 * 0.3 / 10, rel=0.15)
    with pytest.raises(ValueError, match="these movies have no Z"):
        measure(run, calculation="3d")


def test_one_channel_of_two_is_measured(tmp_path):
    drawn = drawn_movies.render(replace(movie("thin", "fast"), shape=SMALL, n_nuclei=5))
    still = np.repeat(drawn[:1], len(drawn), axis=0)
    path = tmp_path / "movies" / "fast" / "day1" / "field1.tif"
    path.parent.mkdir(parents=True)
    metadata = {"axes": "TZCYX", "unit": "um", "spacing": 1.5, "finterval": 600.0, "tunit": "sec"}
    both = np.stack([still, drawn], axis=2)
    tifffile.imwrite(path, both, imagej=True, metadata=metadata, resolution=(1 / 0.3,) * 2)
    run = preprocess(tmp_path / "movies", ("Still", "Moving"))
    with pytest.raises(ValueError, match=r"ENTRY_SETTING_MISSING[\s\S]*entry.channel_id"):
        measure(run)
    fields = pd.read_csv(measure(run, channel_id="Moving").output / "fields.csv")
    speed = fields["Moving__Foreground__speed_xy_median_um_per_min"].item()
    assert speed == pytest.approx(0.8 * 0.3 / 10, rel=0.15)


def test_settings_that_cannot_work_are_refused(thin_run):
    for values, text in (
        ({"depth_speed": True}, "entry.depth_speed: the 2d calculation measures no movement"),
        ({"smoothing_px": 0.0}, "ENTRY_SETTING_INVALID"),
        ({"reliability_value": 120.0}, "percentile must be 0-100"),
        ({"speed": 3}, "not a setting of this brick"),
    ):
        with pytest.raises(ValueError, match=text):
            measure(thin_run, **values)


def test_a_damaged_movie_is_listed_and_the_others_are_measured(tmp_path, monkeypatch):
    run = preprocess(write(tmp_path / "movies"))
    original = entry_measure._measure_movie

    def damaged(inputs, selection, plan):
        if selection.relative_path.startswith("slow"):
            raise entry_measure.PlaneReadError("page 3 cannot be decoded")
        return original(inputs, selection, plan)

    monkeypatch.setattr(entry_measure, "_measure_movie", damaged)
    with pytest.warns(UserWarning, match=r"1 movie\(s\) could not be measured.*slow/day1/field1"):
        result = measure(run)
    assert list(pd.read_csv(result.output / "fields.csv")["condition"]) == ["fast"]
    assert list(result.record["execution"]["failed_images"]) == ["slow/day1/field1.tif"]


def test_nothing_measured_is_refused_and_nothing_is_written(tmp_path):
    stack = flat()
    stack[4] = 0  # this correction cannot scale a black time point
    write_flat(tmp_path / "movies" / "a" / "day1" / "f1.ome.tif", stack)
    run = preprocess(tmp_path / "movies", stacks=False)
    with pytest.raises(ValueError, match=r"NOTHING_MEASURED[\s\S]*a/day1/f1.ome.tif: "):
        measure(run, brightness_correction="global_mean")
    assert not list(tmp_path.glob("*__opticalflow3d_profiler*"))


def test_brightness_that_goes_up_and_down_is_warned_about(tmp_path):
    still = np.repeat(flat(n_t=1, noise_sd=0), 16, axis=0)
    gain = 1.06 ** (8.0 - abs(np.arange(16) - 8.0))
    stack = (still * gain[:, None, None, None] / 1.6).astype("uint16")
    write_flat(tmp_path / "movies" / "a" / "day1" / "f1.ome.tif", stack)
    with pytest.warns(UserWarning, match=r"brightness changes by more than 2%.*a/day1"):
        result = measure(preprocess(tmp_path / "movies", stacks=False))
    column = "qc_brightness_change_per_frame"
    assert abs(pd.read_csv(result.output / "fields.csv")[column].item()) < 0.02  # the average
    assert pd.read_csv(result.output / "fields_over_time.csv")[column].abs().max() > 0.02


@pytest.mark.parametrize("limit", [None, 300])
def test_a_black_time_point_is_counted_and_warned_about(tmp_path, limit):
    stack = flat(n_t=12)
    stack[6] = 0
    write_flat(tmp_path / "movies" / "a" / "day1" / "f1.ome.tif", stack)
    run = preprocess(tmp_path / "movies", stacks=False)
    settings = {"entry": {"area_size_px": 32, **({"intensity_limit": limit} if limit else {})}}
    with pytest.warns(UserWarning, match=r"black time point.*a/day1/f1\.ome\.tif"):
        result = opticalflow3d_profiler.run_folder(run, settings=settings)
    fields = pd.read_csv(result.output / "fields.csv")
    assert fields["qc_black_time_points"].item() == 1
    assert fields["qc_time_points_measured"].item() == (5 if limit else 6)
    curve = pd.read_csv(result.output / "fields_over_time.csv")
    assert list(curve["qc_black_time_points_used"]) == [1] * 6  # t = 3 to 8: 6 is in each window


def test_an_empty_value_has_its_reason(thin_run, tmp_path):
    settings = {"entry": {**BRIGHT, "intensity_limit": 60000}}
    result = opticalflow3d_profiler.run_folder(thin_run, tmp_path / "out", settings=settings)
    fields = pd.read_csv(result.output / "fields.csv")
    assert list(fields["qc_time_points_measured"]) == [0, 0]
    empty = pd.read_csv(result.output / "undefined_values.csv")
    speed = empty[empty["column"] == "DNA__Foreground__speed_xy_median_um_per_min"]
    assert set(speed.loc[speed["t"].notna(), "reason"]) == {"no analysed voxels"}
    assert speed["t"].isna().sum() == 2  # the average of each field has its reason too


def test_each_movie_has_its_own_time_step_and_pixel_sizes(tmp_path):
    for name, step, size in (
        ("a", 10.0, (0.3, 0.3)),
        ("long_step", 20.0, (0.3, 0.3)),
        ("wide_y", 10.0, (0.3, 0.9)),
        ("wide_x", 10.0, (0.9, 0.3)),
    ):
        stack = flat(direction_spread_deg=0)  # all to the right
        write_flat(tmp_path / "movies" / name / "day1" / "f1.ome.tif", stack, step, size)
    result = measure(preprocess(tmp_path / "movies", stacks=False))
    fields = pd.read_csv(result.output / "fields.csv", index_col="condition")
    speed = fields["DNA__Foreground__speed_xy_median_um_per_min"]
    assert speed["long_step"] == pytest.approx(speed["a"] / 2, rel=1e-6)
    assert speed["wide_y"] == pytest.approx(speed["a"], rel=0.15)
    assert speed["wide_x"] == pytest.approx(3 * speed["a"], rel=0.05)


def test_few_slices_for_3d_are_warned_about(tmp_path):
    run = preprocess(write(tmp_path / "movies", "deep", ["flat"], shape=(8, 9, 64, 64)))
    with pytest.warns(UserWarning, match=r"few slices for the 3d calculation[\s\S]*9 slices"):
        opticalflow3d_profiler.run_folder(run, check=True)


def test_what_preprocessing_found_is_passed_on(tmp_path):
    root = tmp_path / "movies"
    for name in ("a", "b"):
        write_flat(root / name / "day1" / "f1.ome.tif", flat(seed=ord(name)))
    (root / "b" / "day1" / "f2.ome.tif").write_bytes(
        (root / "b" / "day1" / "f1.ome.tif").read_bytes()[:20000]
    )
    run = preprocess(root, stacks=False)
    result = measure(run)
    found = (result.output / "report_findings.json").read_bytes()
    assert found == (run / "report_findings.json").read_bytes()
    assert b"f2.ome.tif" in found  # the damaged movie that was left out
    assert "report_findings.json" in result.record["outputs"]
