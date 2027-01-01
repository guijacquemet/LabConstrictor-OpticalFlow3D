"""Preprocess a folder of drawn movies, as a user does from Python."""

from __future__ import annotations

from pathlib import Path

import morphobricks_preprocessing as mp


def preprocess(experiment: Path, channels: tuple[str, ...] = ("DNA",), stacks: bool = True) -> Path:
    """Register and preprocess an experiment folder; return the run folder."""
    scan = mp.scan_dataset(experiment)
    statements = mp.FastStatements(
        channels=list(channels),
        image_type="channels",
        accept_ids=True,
        comparable=True,
        confirmed_on="2027-01-01",
    )
    registered = mp.register_dataset(scan, statements)
    assert registered.published, (registered.blockers, registered.issues)
    plan = (
        mp.plan_preprocessing(experiment, keep_z_stacks=True)
        if stacks
        else (mp.plan_preprocessing(experiment))
    )
    assert plan.ready, plan.problems
    result = mp.preprocess_dataset(plan)
    assert result.written, result.issues
    return Path(result.output_folder)
