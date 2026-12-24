"""Reading a MorphoBricks preprocessing run: same results as the files, and what is refused.

The runs are made with preprocessing's own command line. They need a preprocessing release
later than the app's pin (v0.11.3 does not hand over Z-stacks), so these tests are skipped with
the app's dependencies and run in the CI job ``preprocessing-run`` (profiler_checks.yml).
"""

import dataclasses
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import numpy as np
import opticalflow3d_profiler
import pandas as pd
import pytest
import tifffile
from opticalflow3d_profiler import preprocessed_run
from opticalflow3d_profiler.config import (
    Calibration,
    FeatureSettings,
    FlowParameters,
    ForegroundSpec,
    ImageSpec,
)
from opticalflow3d_profiler.experiment import read_experiment_folder
from opticalflow3d_profiler.image_io import inspect_tiff, read_frames
from opticalflow3d_profiler.pipeline import RunSettings, run_experiment
from opticalflow3d_profiler.preprocessed_run import open_preprocessed_run, supports_volumes
from opticalflow3d_profiler.results import create_run
from opticalflow3d_profiler.synthetic import SyntheticMovie, render
from opticalflow3d_profiler.validation import InputError

MANIFEST = Path(opticalflow3d_profiler.__file__).with_name("morphobricks_consumer.toml")
CLI = "import sys; from morphobricks_preprocessing.cli import main; sys.exit(main())"
needs_volumes = pytest.mark.skipif(
    not supports_volumes(), reason="the installed preprocessing does not hand over Z-stacks"
)


def write_movie(path, frames=9, interval=120.0, seed=0, pixel=0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    movie = SyntheticMovie(
        shape=(frames, 11, 48, 48), n_nuclei=6, velocity=(0.0, 0.1, 0.4), seed=seed, noise_sd=5.0
    )
    metadata = {
        "axes": "TZYX",
        **{f"PhysicalSize{a}": s for a, s in (("X", pixel), ("Y", pixel), ("Z", 1.0))},
        **{f"PhysicalSize{a}Unit": "µm" for a in "XYZ"},
    }
    if interval is not None:
        metadata.update(TimeIncrement=interval, TimeIncrementUnit="s")
    tifffile.imwrite(path, render(movie), ome=True, metadata=metadata)


def preprocess(root):
    """Describe and preprocess ``root/exp`` as a user would; return the run's folder."""
    out = root / "preprocessing"
    common = [str(root / "exp"), "--output", str(out)]
    consumer = ["--consumer", "opticalflow3d", "--consumer-manifest", f"opticalflow3d={MANIFEST}"]
    describe = ["--channels", "Nuclei", "--image-type", "channels", "--accept-ids", "--comparable"]
    describe += ["--confirmed-on", "2026-12-24", "--publish"]
    for command in (
        ["describe", *common, *describe, *consumer],
        ["run", *common, "--no-masks", "--keep-z-stacks", *consumer],
    ):
        done = subprocess.run(
            [sys.executable, "-c", CLI, *command], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return out


def settings_of(source, **changes):
    base = dict(
        axes=source.axes,
        calibration=source.calibration,
        features=FeatureSettings(reliability_value=1e-3, region_size_px=24, min_region_voxels=20),
        foreground=ForegroundSpec(mode="threshold", threshold=300.0),
    )
    return RunSettings(**{**base, **changes})


@pytest.fixture(scope="module")
def preprocessed(tmp_path_factory):
    root = tmp_path_factory.mktemp("preprocessed")
    for seed, condition in enumerate(("ctrl", "drug")):
        write_movie(root / "exp" / condition / "r1" / "pos1.ome.tif", seed=seed)
    return root, preprocess(root)


def test_the_consumer_manifest_declares_single_channel_calibrated_volumes():
    rules = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
    assert rules["consumer"] == preprocessed_run.CONSUMER
    assert rules["dimensions"] == {
        "multichannel_support": False,
        "rgb_support": False,
        "time_support": True,
        "volume_support": "volumes",
        "mixed_volume_support": False,
        "requires_calibration": ["x", "y", "z"],
    }


def test_a_preprocessing_without_volumes_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(preprocessed_run, "supports_volumes", lambda: False)
    with pytest.raises(InputError, match="does not hand Z-stacks to other tools"):
        open_preprocessed_run(tmp_path)


@needs_volumes
def test_the_run_gives_the_metadata_axes_and_calibration(preprocessed):
    root, out = preprocessed
    source = open_preprocessed_run(out)
    native = read_experiment_folder(root / "exp")
    pd.testing.assert_frame_equal(source.metadata, native, check_like=True)
    assert source.axes == "TZYX"
    assert source.calibration == Calibration(0.5, 0.5, 1.0, 2.0, source="preprocessing run")


@needs_volumes
def test_pixels_read_through_the_run_are_the_files_own(preprocessed):
    source = open_preprocessed_run(preprocessed[1])
    path = source.metadata["image_path"][0]
    spec, header = ImageSpec(Path(path), source.axes), inspect_tiff(Path(path))
    through = dataclasses.replace(header, read_volume=source.volume_reader(path))
    expected = read_frames(spec, header, [5, 2])
    found = read_frames(spec, through, [5, 2])
    assert found.dtype == expected.dtype
    np.testing.assert_array_equal(found, expected)


@needs_volumes
def test_a_run_gives_the_same_features_as_the_files_and_records_its_source(preprocessed, tmp_path):
    source = open_preprocessed_run(preprocessed[1])
    settings = settings_of(source)
    tables = []
    for name, given in (("native", None), ("source", source)):
        run = create_run(tmp_path, name)
        manifest = run_experiment(source.metadata, settings, run, source=given)
        assert [f["status"] for f in manifest["fovs"]] == ["complete", "complete"]
        tables.append(pd.read_csv(run / "features" / "features_per_frame.csv"))
        recorded = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))["source"]
        if given is None:
            assert recorded is None
        else:
            assert recorded["run_manifest_sha256"] == source.inputs.manifest_sha256
            assert (run / recorded["folder"]).resolve() == preprocessed[1].resolve()
    pd.testing.assert_frame_equal(*tables)


@needs_volumes
def test_settings_or_tables_that_differ_from_the_run_are_refused_before_a_run_is_claimed(
    preprocessed, tmp_path
):
    source = open_preprocessed_run(preprocessed[1])
    good = settings_of(source)
    other = dataclasses.replace(source.calibration, frame_interval=1.0)
    long_window = dataclasses.replace(good, flow=FlowParameters(t_sig=2.0))
    run = create_run(tmp_path, "run")
    for table, settings, message in (
        (source.metadata.iloc[:1], good, "exactly the images"),
        (source.metadata, dataclasses.replace(good, axes="ZTYX"), "axes"),
        (source.metadata, dataclasses.replace(good, calibration=other), "calibration"),
        (source.metadata, long_window, "too_few_frames.*pos1"),
    ):
        with pytest.raises(InputError, match=message):
            run_experiment(table, settings, run, source=source)
    # the run folder is still free: a corrected call may use it
    assert run_experiment(source.metadata, good, run, flow_only=True, source=source)["fovs"]


@needs_volumes
def test_a_movie_without_a_frame_interval_is_refused(tmp_path):
    write_movie(tmp_path / "exp" / "ctrl" / "r1" / "timed.ome.tif")
    write_movie(tmp_path / "exp" / "ctrl" / "r1" / "untimed.ome.tif", interval=None)
    with pytest.raises(InputError, match="no_frame_interval.*untimed") as refused:
        open_preprocessed_run(preprocess(tmp_path))
    assert "/timed" not in str(refused.value)


@needs_volumes
def test_images_with_different_calibrations_are_refused(tmp_path):
    write_movie(tmp_path / "exp" / "ctrl" / "r1" / "a.ome.tif", interval=120.0)
    write_movie(tmp_path / "exp" / "ctrl" / "r1" / "b.ome.tif", interval=60.0)
    with pytest.raises(InputError, match="needs one calibration"):
        open_preprocessed_run(preprocess(tmp_path))


@needs_volumes
def test_an_image_or_run_changed_meanwhile_is_refused_and_no_table_is_written(tmp_path):
    image = tmp_path / "exp" / "ctrl" / "r1" / "pos1.ome.tif"
    write_movie(image)
    out = preprocess(tmp_path)
    source = open_preprocessed_run(out)
    source.refuse_changed()
    manifest = out / "run_manifest.json"
    published = manifest.read_bytes()
    manifest.write_bytes(published + b"\n")
    with pytest.raises(InputError, match="published again"):
        source.refuse_changed()
    manifest.write_bytes(published)
    write_movie(image, seed=7)
    run = create_run(tmp_path / "results", "run")
    with pytest.raises(InputError, match="changed"):
        run_experiment(source.metadata, settings_of(source), run, source=source)
    assert not list(run.rglob("*.csv"))
    assert not (run / "run_manifest.json").exists()


@needs_volumes
def test_a_folder_that_is_no_run_is_refused(tmp_path):
    with pytest.raises(InputError, match="cannot be used"):
        open_preprocessed_run(tmp_path)
