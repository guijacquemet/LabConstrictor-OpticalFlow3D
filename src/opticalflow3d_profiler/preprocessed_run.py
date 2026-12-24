"""Read the fields of view of a MorphoBricks preprocessing run (I/O).

:func:`open_preprocessed_run` opens a finished run with preprocessing's own ``RunInputs``,
checks it against this package's ``morphobricks_consumer.toml`` and turns it into what
:func:`~opticalflow3d_profiler.pipeline.run_experiment` needs: the metadata table, the axes and
the calibration the run recorded. Given as ``source``, it also supplies the pixels, so an image
changed since the preprocessing run is refused.

The consumer manifest cannot state two needs of optical flow, which are checked here: a known
frame interval (when the run is opened) and enough time points for the time window (before a
run folder is claimed). Nothing is guessed, and no image is dropped: one unsuitable image
refuses the whole run.

Z-stack runs need a preprocessing release later than v0.11.3, which the app still pins.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import morphobricks_preprocessing as preprocessing
import numpy as np
import pandas as pd

from .config import Calibration, FlowParameters
from .discovery import FOV_KEY
from .experiment import validate_metadata
from .image_io import TIME_UNIT_TO_MINUTE
from .results import distribution_identity, relative
from .validation import InputError, check_time_and_depth

if TYPE_CHECKING:
    from .pipeline import RunSettings

CONSUMER = "opticalflow3d"
SHOWN = 5
"""The most images one refusal names."""


@dataclass(frozen=True)
class PreprocessedRun:
    """A preprocessing run the profiler can process.

    Attributes
    ----------
    inputs
        Preprocessing's ``RunInputs``.
    metadata
        One row per image, as :func:`~opticalflow3d_profiler.experiment.validate_metadata`
        returns it.
    axes
        Axis letters of every image, in file order.
    calibration
        The recorded calibration, the same for every image.
    """

    inputs: Any
    metadata: pd.DataFrame
    axes: str
    calibration: Calibration

    def check(self, metadata: pd.DataFrame, settings: RunSettings) -> None:
        """Refuse a table or settings that differ from the run, or a movie that is too short.

        ``settings.flow`` must have its mode resolved
        (:func:`~opticalflow3d_profiler.pipeline.checked_settings`).

        Raises
        ------
        InputError
            Naming what differs, or the images without enough time points or Z slices.
        """
        columns = ["fov_uid", "image_path"]
        given = metadata[columns].astype(str).sort_values("fov_uid").to_numpy()
        if not np.array_equal(given, self.metadata[columns].astype(str).to_numpy()):
            raise InputError(
                "The metadata table does not list exactly the images of the preprocessing run; "
                "pass the run's own table (source.metadata)."
            )
        if settings.axes.strip().upper() != self.axes:
            raise InputError(
                f"The settings give the axes {settings.axes}, but the preprocessing run "
                f"recorded {self.axes}."
            )
        if _sizes(settings.calibration) != _sizes(self.calibration):
            raise InputError(
                "The settings give another calibration than the preprocessing run recorded; "
                "use source.calibration, or correct the calibration in preprocessing."
            )
        self._check_extent(settings.flow)

    def _check_extent(self, flow: FlowParameters) -> None:
        """Refuse the run when an image is too short or too shallow for the optical flow."""
        found: dict[str, list[str]] = {}
        for fov in self.inputs.fovs():
            for issue in check_time_and_depth(fov.t_count, fov.z_count, flow):
                if issue.severity == "error":
                    text = f"{issue.code}: {issue.message}"
                    found.setdefault(text, []).append(fov.relative_path)
        if found:
            raise InputError(" | ".join(f"{text} ({_named(p)})" for text, p in found.items()))

    def volume_reader(self, image_path: str) -> Callable[[int], np.ndarray]:
        """Return the function that reads the ZYX volume of one image at a time point."""
        path = Path(image_path).relative_to(self.inputs.experiment_root).as_posix()
        image = self.inputs.read_image(path, volume=True)
        return lambda t: np.stack([image[t, z][0] for z in range(image.shape[1])])

    def refuse_changed(self) -> None:
        """Refuse to go on when the run or one of its images changed since it was opened.

        Raises
        ------
        InputError
            When the run was published again, or an image was changed or removed.
        """
        manifest = Path(self.inputs.output_folder) / "run_manifest.json"
        try:
            self.inputs.refuse_changed_content()
            digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        except (ValueError, OSError) as error:
            raise InputError(f"The preprocessing run changed meanwhile: {error}") from error
        if digest != self.inputs.manifest_sha256:
            raise InputError(
                "The preprocessing run was published again while it was being processed; "
                "start a new profiler run."
            )

    def record(self, run_dir: Path) -> dict[str, Any]:
        """Return what the run manifest records about this source."""
        return {
            "kind": "morphobricks-preprocessing run",
            "consumer": CONSUMER,
            "folder": relative(Path(self.inputs.output_folder), run_dir),
            "run_manifest_sha256": self.inputs.manifest_sha256,
            "reader": distribution_identity("morphobricks-preprocessing"),
        }


def supports_volumes() -> bool:
    """Return whether the installed preprocessing hands Z-stacks to other tools.

    v0.11.3 records Z-stacks but refuses to open them; ``refuse_changed_content`` came with the
    versions that do.
    """
    return hasattr(preprocessing.RunInputs, "refuse_changed_content")


def open_preprocessed_run(
    output_folder: Path, experiment_root: Path | None = None
) -> PreprocessedRun:
    """Open a finished preprocessing run and check that the profiler can use it.

    Parameters
    ----------
    output_folder
        The preprocessing run's output folder.
    experiment_root
        Where the images are now; by default where the run read them.

    Returns
    -------
    PreprocessedRun
        The run, with the metadata, axes and calibration it recorded.

    Raises
    ------
    InputError
        When the installed preprocessing cannot hand over Z-stacks, the run is unfinished,
        changed or not accepted by the consumer manifest, an image has no frame interval, or
        the images do not share one axis order and one calibration.
    """
    if not supports_volumes():
        version = distribution_identity("morphobricks-preprocessing")["version"]
        raise InputError(
            f"The installed morphobricks-preprocessing ({version}) does not hand Z-stacks to "
            "other tools; reading a preprocessing run needs a later version."
        )
    try:
        inputs = preprocessing.RunInputs.open(output_folder, experiment_root)
        inputs.check_consumer_file(__package__)
        fovs = inputs.fovs()
    except (ValueError, OSError) as error:
        raise InputError(f"The preprocessing run cannot be used: {error}") from error
    if not fovs:
        raise InputError("The preprocessing run holds no image.")
    calibration = _one_calibration(inputs, fovs)
    axes = _one_axis_order(fovs)
    rows = [
        {
            **dict(zip(FOV_KEY, fov.key, strict=True)),
            "image_path": (Path(inputs.experiment_root) / fov.relative_path).as_posix(),
            "source_relative_path": fov.relative_path,
        }
        for fov in fovs
    ]
    return PreprocessedRun(inputs, validate_metadata(pd.DataFrame(rows)), axes, calibration)


def _one_axis_order(fovs: tuple[Any, ...]) -> str:
    """Return the axis letters every image shares, or refuse the run."""
    orders: dict[str, list[str]] = {}
    for fov in fovs:
        letters = "".join(role or "?" for role in fov.roles)
        orders.setdefault(letters, []).append(fov.relative_path)
    unnamed = [path for letters, paths in orders.items() if "?" in letters for path in paths]
    if unnamed:
        raise InputError(f"An axis has no role in the preprocessing run ({_named(unnamed)}).")
    if len(orders) > 1:
        raise InputError(
            "One profiler run needs one axis order; the preprocessing run holds "
            + "; ".join(f"{letters} ({_named(paths)})" for letters, paths in orders.items())
        )
    return next(iter(orders))


def _one_calibration(inputs: Any, fovs: tuple[Any, ...]) -> Calibration:  # noqa: ANN401
    """Return the calibration every image shares, in µm and minutes, or refuse the run."""
    found: dict[tuple[float, ...], list[str]] = {}
    without = []
    for fov in fovs:
        sizes = inputs.pixel_sizes(fov)
        step = sizes["T"]
        if step.value is None or step.unit not in TIME_UNIT_TO_MINUTE:
            without.append(fov.relative_path)
            continue
        key = (
            *(sizes[axis].micrometers() for axis in "XYZ"),
            step.value * TIME_UNIT_TO_MINUTE[step.unit],
        )
        found.setdefault(key, []).append(fov.relative_path)
    if without:
        raise InputError(
            "no_frame_interval: the preprocessing run records no time between frames for "
            f"{_named(without)}. Speeds per minute need it: write it into the image header "
            "and run preprocessing again."
        )
    if len(found) > 1:
        groups = "; ".join(
            f"X {x:g}, Y {y:g}, Z {z:g} µm, {t:g} min ({_named(paths)})"
            for (x, y, z, t), paths in found.items()
        )
        raise InputError(
            f"One profiler run needs one calibration; the preprocessing run holds {groups}. "
            "Process different acquisition settings as separate runs."
        )
    return Calibration(*next(iter(found)), source="preprocessing run")


def _sizes(calibration: Calibration) -> tuple[float | None, ...]:
    """Return the four sizes of a calibration, without its source."""
    return (
        calibration.pixel_size_x,
        calibration.pixel_size_y,
        calibration.pixel_size_z,
        calibration.frame_interval,
    )


def _named(paths: list[str]) -> str:
    """Return up to :data:`SHOWN` paths and how many more there are."""
    more = f" and {len(paths) - SHOWN} more" if len(paths) > SHOWN else ""
    return ", ".join(sorted(paths)[:SHOWN]) + more
