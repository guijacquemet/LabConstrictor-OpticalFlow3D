"""Measure the movement in a preprocessing run: one table with one row for each field (I/O).

:func:`run_folder` follows the order every MorphoBricks program follows (MorphoBricks-Spec ADR
0007). Every refusal comes before a pixel is read, except when no movie can be measured; then
nothing is written either:

1. open the run and check it against ``morphobricks_consumer.toml``;
2. the settings (``defaults.toml``, ``entry_settings.json``), every problem at once;
3. the channel, the pixel sizes, the time step, 2D or 3D, and the number of time points;
4. the place of the output, and whether the same run was already made (it is then reused);
5. measure (:mod:`~opticalflow3d_profiler.entry_measure`), then publish the folder in one step.
"""

from __future__ import annotations

import os
import shutil
import warnings
from collections.abc import Mapping, Sequence
from pathlib import Path

from morphobricks_preprocessing import (
    ENTRY_FILENAME,
    Capabilities,
    EntryDeclaration,
    EntryResult,
    InvalidSetting,
    Request,
    RunInputs,
    brick_identity,
    build_record,
    check_entry_record,
    check_output_place,
    default_output,
    entry_setting_invalid,
    output_files,
    pass_findings_on,
    publish,
    read_declaration,
    recorded_settings,
    resolve_settings,
    resolver_part,
    reuse_or_refuse,
    run_folder_part,
    settings_used_text,
    source_part,
    staging_folder,
    write_entry_record,
)

from . import entry_measure
from .flow_backend import upstream_identity
from .validation import check_feature_settings, check_sigmas

BRICK_ID = "opticalflow3d_profiler"
RESOLVER_VERSIONS = frozenset({5})
HERE = Path(__file__).parent


def declaration() -> EntryDeclaration:
    """Return the settings this program knows, with their types and defaults."""
    return read_declaration(BRICK_ID, HERE / "defaults.toml", HERE / "entry_settings.json")


def _settings(inputs: RunInputs, given: object) -> object:
    """Return the settings of the run; ``given`` may be an earlier output folder."""
    recorded = None
    if isinstance(given, str | os.PathLike) and (Path(given) / ENTRY_FILENAME).is_file():
        given, recorded = None, recorded_settings(check_entry_record(Path(given) / ENTRY_FILENAME))
    found = resolve_settings(declaration(), given, inputs=inputs, recorded=recorded)
    plan = entry_measure.plan(found.values)
    issues = check_sigmas(plan.flow) + check_feature_settings(plan.features, plan.foreground)
    problems = [
        InvalidSetting("entry", issue.message.rstrip("."), "Correct the value.")
        for issue in issues
        if issue.severity == "error"
    ]
    if problems:
        raise entry_setting_invalid(problems)
    return found


def _selected(inputs: RunInputs, values: Mapping[str, object]) -> tuple[object, tuple]:
    """Return the resolved request and what to read of each movie (the chosen channel)."""
    stacks = any(fov.z_count > 1 for fov in inputs.fovs())
    resolved = inputs.resolve_request(
        Request(
            channel_ids=(values["entry.channel_id"],),
            planes="volume" if stacks else "plane",
            capabilities=Capabilities(volume_support=True),
            device=values["common.device"],
        )
    )
    return resolved, resolved.require()


def run_folder(
    run_folder: str | os.PathLike,
    output: str | os.PathLike | None = None,
    *,
    experiment_root: str | os.PathLike | None = None,
    check: bool = False,
    settings: str | os.PathLike | Mapping | None = None,
) -> EntryResult:
    """Measure the movement in every movie of a preprocessing run.

    Parameters
    ----------
    run_folder
        The output folder of preprocessing. Its images are movies, or movies of Z-stacks.
    output
        A new folder; by default ``<run folder>__opticalflow3d_profiler`` beside the run.
    experiment_root
        Where the images are now, only when they were moved.
    check
        True: every check, nothing measured or written.
    settings
        A settings file (TOML), a mapping such as ``{"entry": {"intensity_limit": 300}}``, or an
        earlier output folder, whose settings are used again. ``defaults.toml`` explains each.

    Returns
    -------
    morphobricks_preprocessing.EntryResult
        ``output`` (the folder with ``fields.csv``), ``reused`` and the ``record`` of the run.

    Raises
    ------
    RunInputsError, EntryError
        The refusals of preprocessing and of the settings, each with its code.
    InputError
        ``CALIBRATION_REFUSED``, before any pixel is read; ``NOTHING_MEASURED``, when every movie
        failed.
    """
    inputs = RunInputs.open(run_folder, experiment_root)
    inputs.check_consumer_file(BRICK_ID)
    found = _settings(inputs, settings)
    resolved, chosen = _selected(inputs, found.values)
    plan = entry_measure.prepare(inputs, chosen, entry_measure.plan(found.values))
    target = check_output_place(
        output if output is not None else default_output(inputs.output_folder, BRICK_ID),
        inputs.output_folder,
        inputs.experiment_root,
        inputs.masks_root,
    )
    brick = {**brick_identity(BRICK_ID, BRICK_ID), "method": upstream_identity()}

    def record(outputs: Mapping[str, str], failed: Sequence[str] = ()) -> dict[str, object]:
        return build_record(
            brick=brick,
            run_folder=run_folder_part(inputs),
            source=source_part(inputs, [s.relative_path for s in chosen], []),
            resolver=resolver_part(resolved.provenance),
            settings=found,
            outputs=outputs,
            execution={"device": found.values["common.device"], "failed_images": sorted(failed)},
            locations={"experiment_root": str(inputs.experiment_root), "masks_root": None},
        )

    planned = record({})
    for message in plan.warnings:
        warnings.warn(message, UserWarning, stacklevel=2)
    reused = reuse_or_refuse(target, planned, supported_resolver_versions=RESOLVER_VERSIONS)
    if reused is not None:
        return reused
    if check:
        return EntryResult(target, False, planned)
    staging = staging_folder(target)
    try:
        failed = entry_measure.measure(inputs, chosen, plan, staging)
        pass_findings_on(inputs, staging, "OpticalFlow3D Profiler")
        text = settings_used_text(found.record())
        (staging / "settings_used.toml").write_text(text, encoding="utf-8", newline="\n")
        written = record(output_files(staging), failed)
        write_entry_record(staging, written)
        if publish(staging, target):
            return EntryResult(target, False, written)
    finally:  # published: the staging folder is gone; else nothing half-written stays
        shutil.rmtree(staging, ignore_errors=True)
    again = reuse_or_refuse(target, planned, supported_resolver_versions=RESOLVER_VERSIONS)
    if again is None:
        raise FileNotFoundError(f"{target} was published by another run and then removed")
    return again
