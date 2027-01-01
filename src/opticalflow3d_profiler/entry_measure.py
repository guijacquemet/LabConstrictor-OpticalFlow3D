"""What :mod:`~opticalflow3d_profiler.entry` measures in each movie, and its tables (I/O).

The calculation is the one of the notebook: :func:`~.flow_backend.flow_window` on each window of
time points, :func:`~.flow_features.frame_features`, then :func:`~.temporal_features.aggregate_fov`.
Here the planes, the pixel sizes and the names come from the preprocessing run, and the velocity
images are not kept. The tables:

- ``fields.csv``: one row for each field, averaged over time; this one goes to MorphoCoverage;
- ``fields_over_time.csv``: the same columns for each time point, for curves (never repeats);
- ``undefined_values.csv``: why a value is empty;
- ``failed_images.csv``: the movies that could not be measured, and why;
- ``columns.json``: what each column means, and its unit.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pandas as pd
from morphobricks_preprocessing import (
    CANONICAL_ID_COLUMNS,
    InvalidSetting,
    PlaneReadError,
    RunInputs,
    canonical_ids,
    entry_setting_invalid,
    image_at_fault,
)

from .brightness import WARNING_CHANGE_PER_FRAME
from .config import Calibration, FeatureSettings, FlowParameters, ForegroundSpec
from .feature_dictionary import FeatureDef, dictionary_records, frame_dictionary
from .flow_backend import estimate_resources, flow_window
from .flow_features import VelocityScale, frame_features, velocity_scale
from .foreground import threshold_frame
from .image_io import TIME_UNIT_TO_MINUTE
from .pipeline import marked_brightness_change
from .results import write_csv, write_json
from .temporal_features import aggregate_fov, fov_dictionary
from .validation import InputError, check_time_and_depth, output_frame_map, resolve_flow_mode

KEY = ("condition", "biological_repeat", "technical_repeat", "position_id")
MODES = {"auto": "auto", "2d": "xy_per_slice", "3d": "xyz"}
MEASURES = (
    "speed_xy_median",
    "coherence_xy_global",
    "coherence_xy_local",
    "xy_angular_dispersion",
    "regional_speed_cv",
)
"""The measures given to MorphoCoverage, in the order of the questions they answer."""
DEPTH = "vz_mean"
CHECKS = (
    "xy_dominant_direction_deg",
    "qc_reliability_median",
    "qc_reliable_fraction",
    "qc_object_mean_voxels",
    "qc_brightness_change_per_frame",
)
"""What stays beside the measures: a difference here can look like a difference in movement."""
UNIT_IN_NAME = {
    "µm/min": "um_per_min",
    "px/frame": "px_per_frame",
    "slice/frame": "slices_per_frame",
}


class CalibrationRefusedError(InputError):
    """The movies of one run cannot be given in one unit."""

    code = "CALIBRATION_REFUSED"


@dataclass(frozen=True)
class Plan:
    """What is measured, and (after :func:`prepare`) each movie's calibration and problems."""

    channel_id: str
    flow: FlowParameters
    features: FeatureSettings
    foreground: ForegroundSpec
    depth: bool
    calibrations: dict[str, Calibration] = field(default_factory=dict)
    too_short: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def region(self) -> str:
        """Return the measured region's name in the columns."""
        return "whole" if self.foreground.mode == "none" else "Foreground"

    @property
    def definitions(self) -> list[FeatureDef]:
        """Return the definitions of the columns, in the order of the tables."""
        known = {d.name: d for d in frame_dictionary("xy")}
        return [known[k] for k in (*MEASURES, *((DEPTH,) if self.depth else ()), *CHECKS)]

    def column(self, definition: FeatureDef, scale: VelocityScale) -> str:
        """Return a column's name: channel, region and measure, with the unit of a speed."""
        name = definition.name
        if name in CHECKS:
            return name if name.startswith("qc_") else f"qc_{name}"
        unit = {"lateral": scale.lateral_unit, "axial": scale.axial_unit}.get(definition.unit)
        parts = ["experimental"] if name == DEPTH else []
        parts += [name, *([UNIT_IN_NAME[unit]] if unit else [])]
        return f"{self.channel_id}__{self.region}__{'_'.join(parts)}"


def plan(values: Mapping[str, object]) -> Plan:
    """Return the settings of :mod:`~opticalflow3d_profiler.entry` as those of the calculation."""
    limit = values.get("entry.intensity_limit")
    return Plan(
        channel_id=values["entry.channel_id"],
        flow=FlowParameters(
            xyz_sig=values["entry.smoothing_px"],
            t_sig=values["entry.smoothing_frames"],
            w_sig=values["entry.neighbourhood_px"],
            brightness_equalisation=values["entry.brightness_correction"],
            mode=MODES[values["entry.calculation"]],
        ),
        features=FeatureSettings(
            reliability_mode=values["entry.reliability"],
            reliability_value=values["entry.reliability_value"],
            region_size_px=values["entry.area_size_px"],
        ),
        foreground=ForegroundSpec() if limit is None else ForegroundSpec("threshold", limit),
        depth=values["entry.depth_speed"],
    )


def recorded_calibration(sizes: Mapping[str, object]) -> Calibration:
    """Return the pixel sizes (µm) and the time step (min) the run records; None when unknown."""
    step = sizes["T"]
    known = step.value is not None and step.unit in TIME_UNIT_TO_MINUTE
    return Calibration(
        *(sizes[axis].micrometers() for axis in "XYZ"),
        step.value * TIME_UNIT_TO_MINUTE[step.unit] if known else None,
        source="preprocessing run",
    )


def _resolved_flow(
    plan_: Plan, calibrations: Mapping[str, Calibration], stacks: bool
) -> FlowParameters:
    """Return the calculation, 2D or 3D, that every movie of the run gets."""
    if not stacks:
        if plan_.flow.mode == "xyz":
            reason = "these movies have no Z, and the 3d calculation needs Z-stacks"
            raise _setting("calculation", reason, 'Use "2d" or "auto".')
        return replace(plan_.flow, mode="xy_per_slice")
    try:
        found = {resolve_flow_mode(plan_.flow, c).mode for c in calibrations.values()}
    except InputError:
        reason = "a Z-stack has no pixel size or no distance between slices, so auto cannot choose"
        raise _setting("calculation", reason, 'Give "2d" or "3d".') from None
    if len(found) > 1:
        reason = "the distance between slices differs: auto gives 2d for some movies, 3d for others"
        raise _setting("calculation", reason, 'Give "2d" or "3d" for all.')
    return replace(plan_.flow, mode=found.pop())


def _setting(name: str, reason: str, fix: str) -> Exception:
    """Return the shared refusal of one setting on this run."""
    return entry_setting_invalid([InvalidSetting(f"entry.{name}", reason, fix)])


def prepare(inputs: RunInputs, chosen: Sequence[object], plan_: Plan) -> Plan:
    """Check every movie against the settings, before any pixel is read.

    Raises
    ------
    EntryError
        ``ENTRY_SETTING_INVALID``: 2D or 3D cannot be chosen, depth speed without 3D, or no movie
        has enough time points.
    CalibrationRefusedError
        Some movies can be given in µm per minute and others cannot.
    """
    fovs = {fov.relative_path: fov for fov in inputs.fovs()}
    fovs = {s.relative_path: fovs[s.relative_path] for s in chosen}
    calibrations = {path: recorded_calibration(inputs.pixel_sizes(path)) for path in fovs}
    flow = _resolved_flow(plan_, calibrations, any(f.z_count > 1 for f in fovs.values()))
    if plan_.depth and flow.mode != "xyz":
        reason = "the 2d calculation measures no movement in depth"
        raise _setting("depth_speed", reason, 'Use false, or calculation = "3d".')
    short, thin = {}, {}
    for path, fov in fovs.items():
        for issue in check_time_and_depth(fov.t_count, fov.z_count, flow):
            (short if issue.severity == "error" else thin)[path] = issue.message
    if len(short) == len(fovs):
        most = max(f.t_count for f in fovs.values())
        reason = (
            f"each value uses {flow.window_length} time points, and the longest movie has {most}"
        )
        fix = f"Record at least {flow.window_length} time points in each movie."
        raise _setting("smoothing_frames", reason, fix)
    return replace(
        plan_,
        flow=flow,
        calibrations=calibrations,
        too_short=short,
        warnings=(
            *_warnings(calibrations, short, thin, plan_.depth),
            *_memory_warning(inputs, fovs, flow),
        ),
    )


def _warnings(
    calibrations: Mapping[str, Calibration],
    short: Mapping[str, str],
    thin: Mapping[str, str],
    depth: bool,
) -> list[str]:
    """Return what to tell before measuring; refuse movies that do not share one unit."""
    found = []
    units = {path: velocity_scale(c) for path, c in calibrations.items()}
    needed = {"lateral_unit": "pixel size or no time step"}
    if depth:
        needed["axial_unit"] = "distance between slices"
    for unit, missing in needed.items():
        without = sorted(p for p, scale in units.items() if getattr(scale, unit) != "µm/min")
        if 0 < len(without) < len(units):
            raise CalibrationRefusedError(
                f"CALIBRATION_REFUSED: {len(without)} of {len(units)} movies have no {missing} in "
                f"their header (first: {without[0]}), so the speeds of this run have no common "
                "unit. Correct these files, or make them a run of their own."
            )
    if next(iter(units.values())).lateral_unit == "px/frame":
        steps = all(c.frame_interval is not None for c in calibrations.values())
        found.append(
            f"The image headers give no {'pixel size' if steps else 'time step'}: speeds are in "
            "pixels per frame, and the column names say so. Compare only movies taken with the "
            "same pixel size and the same time step."
        )
    if short:
        listed = ", ".join(sorted(short))
        found.append(f"{len(short)} movie(s) are too short and give no row: {listed}.")
    if thin:
        found.append(
            f"{len(thin)} movie(s) have few slices for the 3d calculation, so movement in depth is "
            f"uncertain: {', '.join(sorted(thin))}. {next(iter(thin.values()))}"
        )
    return found


def _memory_warning(
    inputs: RunInputs, fovs: Mapping[str, object], flow: FlowParameters
) -> list[str]:
    """Return a warning when the largest movie needs more memory than is free (headers only)."""
    images = [inputs.read_image(path, volume=True) for path in fovs]
    largest = max(images, key=lambda image: math.prod(image.shape[i] for i in (1, 3, 4)))
    dims = {axis: largest.shape[i] for i, axis in enumerate("TZCYX")}
    need = estimate_resources(dims, largest.dtype.itemsize, flow, Path.cwd())
    if need.available_ram_bytes is None or need.peak_ram_bytes <= need.available_ram_bytes:
        return []
    return need.warnings()[:1]


def _frames(
    inputs: RunInputs, selection: object, plan_: Plan, held: dict[int, np.ndarray], wanted: range
) -> np.ndarray:
    """Return the time points ``wanted`` as TZYX; only those of the last window are ``held``."""
    channel = selection.index_of(plan_.channel_id)
    slices = selection.planes[0].z
    for t in [t for t in held if t not in wanted]:
        del held[t]
    for t in wanted:
        if t not in held:
            held[t] = np.stack(
                [inputs.read_plane(selection.relative_path, z=z, t=t)[channel] for z in slices]
            )
    return np.stack([held[t] for t in wanted])


def _measure_movie(inputs: RunInputs, selection: object, plan_: Plan) -> list[dict[str, object]]:
    """Return each time point's features, the reasons of the empty ones and the black time points.

    A black time point (every pixel 0) disturbs every window that holds it; it is only reported.
    """
    calibration = plan_.calibrations[selection.relative_path]
    half = plan_.flow.half_window
    held: dict[int, np.ndarray] = {}
    rows = []
    for t in output_frame_map(len(selection.planes), plan_.flow):
        window = _frames(inputs, selection, plan_, held, range(t - half, t + half + 1))
        flow, brightness = flow_window(window, plan_.flow)
        limit = plan_.foreground.threshold
        bright = None if limit is None else threshold_frame(window[half], limit)
        found = frame_features(flow, bright, None, calibration, plan_.features)
        found.put(
            "qc_brightness_change_per_frame",
            brightness["brightness_change_per_frame"],
            "the mean intensity of the time point is not above 0",
        )
        means = brightness["window_mean_intensity"]
        black = {t - half + i for i, mean in enumerate(means) if mean == 0}
        rows.append({"t": t, "values": found.values, "undefined": found.undefined, "black": black})
    return rows


def measure(inputs: RunInputs, chosen: Sequence[object], plan_: Plan, folder: Path) -> list[str]:
    """Measure every movie, write the tables into ``folder`` and return the movies that failed.

    Raises
    ------
    InputError
        ``NOTHING_MEASURED``: every movie failed. Nothing is written.
    """
    definitions = plan_.definitions
    scale = velocity_scale(next(iter(plan_.calibrations.values())))
    names = {d.name: plan_.column(d, scale) for d in definitions}
    calculation = "2d" if plan_.flow.mode == "xy_per_slice" else "3d"
    fields, over_time, undefined, failed = [], [], [], []
    black, changing = {}, []
    for selection in chosen:
        path = selection.relative_path
        who = {**dict(zip(KEY, selection.key, strict=True)), **canonical_ids(selection)}
        try:
            if path in plan_.too_short:
                raise InputError(plan_.too_short[path])
            rows = _measure_movie(inputs, selection, plan_)
        except (InputError, PlaneReadError, ValueError) as error:
            if not isinstance(error, InputError) and not image_at_fault(error):
                raise
            failed.append({**who, "image": path, "reason": str(error)})
            continue
        step = plan_.calibrations[path].frame_interval
        means, reasons = aggregate_fov([row["values"] for row in rows], definitions)
        dark = sorted(set().union(*(row["black"] for row in rows)))
        if dark:
            black[path] = dark
        if marked_brightness_change(
            row["values"]["qc_brightness_change_per_frame"] for row in rows
        ):
            changing.append(path)
        about = {
            "qc_calculation": calculation,
            "qc_time_points_measured": sum(
                math.isfinite(row["values"][MEASURES[0]]) for row in rows
            ),
            "qc_black_time_points": len(dark),
        }
        fields.append({**who, **{names[k]: means[k] for k in names}, **about})
        undefined += [
            {**who, "t": None, "column": names[k], "reason": why} for k, why in reasons.items()
        ]
        for row in rows:
            time = {"t": row["t"], "time_min": row["t"] * step if step else None}
            used = {"qc_black_time_points_used": len(row["black"])}
            over_time.append({**who, **time, **{names[k]: row["values"][k] for k in names}, **used})
            undefined += [
                {**who, "t": row["t"], "column": names[k], "reason": why}
                for k, why in row["undefined"].items()
                if k in names
            ]
    if not fields:
        reasons = "\n".join(f"- {row['image']}: {row['reason']}" for row in failed)
        raise InputError(f"NOTHING_MEASURED: no movie could be measured.\n{reasons}")
    _write(folder, fields, over_time, undefined, failed, names)
    units = {"lateral": scale.lateral_unit, "axial": scale.axial_unit}
    described = [replace(d, name=names[d.name]) for d in fov_dictionary(definitions)]
    described = [replace(d, unit=units.get(d.unit, d.unit)) for d in described]
    write_json(folder / "columns.json", {"columns": dictionary_records(described)})
    broken = [row["image"] for row in failed if row["image"] not in plan_.too_short]
    for message in _result_warnings(broken, black, changing):
        warnings.warn(message, UserWarning, stacklevel=3)
    return [row["image"] for row in failed]


def _write(
    folder: Path,
    fields: list[dict],
    over_time: list[dict],
    undefined: list[dict],
    failed: list[dict],
    names: Mapping[str, str],
) -> None:
    """Write the four tables; one without a row keeps its columns."""
    who = [*KEY, *CANONICAL_ID_COLUMNS]
    for name, rows, columns in (
        ("fields", fields, [*who, *names.values()]),
        ("fields_over_time", over_time, [*who, "t", "time_min", *names.values()]),
        ("undefined_values", undefined, [*who, "t", "column", "reason"]),
        ("failed_images", failed, [*who, "image", "reason"]),
    ):
        table = pd.DataFrame(rows) if rows else pd.DataFrame(columns=columns)
        if name == "undefined_values" and rows:
            table["t"] = table["t"].astype("Int64")
        write_csv(folder / f"{name}.csv", table)


def _result_warnings(
    broken: Sequence[str], black: Mapping[str, Sequence[int]], changing: Sequence[str]
) -> list[str]:
    """Return what to tell after measuring; each message names the movies."""
    found = []
    if broken:
        found.append(
            f"{len(broken)} movie(s) could not be measured and give no row: {', '.join(broken)}. "
            "failed_images.csv says why."
        )
    if black:
        listed = "; ".join(f"{p} (t = {', '.join(map(str, t))})" for p, t in black.items())
        found.append(
            f"{len(black)} movie(s) have a black time point (every pixel is 0): {listed}. Its own "
            "speed is 0, or empty with an intensity limit, and the time points near it look too "
            "fast. All of them are still in the averages of fields.csv: see qc_black_time_points "
            "there, and the curve in fields_over_time.csv, before you use these movies."
        )
    if changing:
        found.append(
            f"In {len(changing)} movie(s) the brightness changes by more than "
            f"{WARNING_CHANGE_PER_FRAME:.0%} per time point, and part of it can be read as "
            f"movement: {', '.join(changing)}. See qc_brightness_change_per_frame in "
            "fields_over_time.csv, and the setting brightness_correction."
        )
    return found
