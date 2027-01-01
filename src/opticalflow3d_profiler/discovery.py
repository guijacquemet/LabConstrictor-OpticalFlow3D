"""Find the fields of view of a MorphoBricks experiment folder (I/O, names only).

The folder rules are MorphoBricks preprocessing's own (``discover_experiment``, contract §1),
used directly: preprocessing is a dependency (release v0.13.0a1). The layout is::

    <experiment root>/<condition>/<biological repeat>/<technical repeat>/<image>.tif

- Only images in leaf folders are fields of view; every level is optional and a missing level
  is ``single``.
- ``position_id`` is the image name without ``.tif``/``.tiff`` (and ``.ome``). A field of view
  is identified by condition, biological repeat, technical repeat and ``position_id``.
- Every structural error preprocessing reports (``tiff_outside_leaf``,
  ``reserved_folder_name``, ``case_conflict``, ``invalid_name``, ``duplicate_position_id``,
  images named as masks, ...) is refused with its code and message.

This module only turns preprocessing's result into the profiler's table. It also refuses
OME-Zarr images, which this tool does not read. Nothing is read from image contents here,
and no label is taken from a file name.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

import morphobricks_preprocessing as preprocessing
import pandas as pd

from .validation import InputError

LEVELS = ("condition", "biological_repeat", "technical_repeat")
FOV_KEY = (*LEVELS, "position_id")
READ_SUFFIXES = (".tif", ".tiff")
"""The image files this tool reads; preprocessing also finds OME-Zarr and Aperio SVS."""


def position_id(name: str) -> str:
    """Return the MorphoBricks ``position_id`` of an image file name (preprocessing's rule).

    Raises
    ------
    InputError
        When the name gives no usable identifier.
    """
    try:
        return check_identity_text(preprocessing.position_id(name), "position_id", name)
    except (ValueError, preprocessing.IdentityError) as error:
        raise InputError(
            f"invalid_name: {name} gives no usable position name ({error})."
        ) from error


def check_identity_text(value: str, field: str, where: str) -> str:
    """Return ``value`` if it is a usable identity (preprocessing's rule), else refuse it.

    Raises
    ------
    InputError
        For outer whitespace, an empty value or a value read as missing (``NA``, ``nan``...).
    """
    try:
        return preprocessing.check_identity_text(value, field)
    except (ValueError, preprocessing.IdentityError) as error:
        raise InputError(f"invalid_name: {field} {value!r} in {where}: {error}") from error


def discover_experiment(root: Path) -> pd.DataFrame:
    """Return one row per field of view of a MorphoBricks experiment folder.

    Parameters
    ----------
    root
        Experiment folder.

    Returns
    -------
    pandas.DataFrame
        ``condition``, ``biological_repeat``, ``technical_repeat``, ``position_id``,
        ``image_path`` and ``source_relative_path``, sorted by the field-of-view key;
        preprocessing's warnings in ``attrs["discovery_warnings"]``.

    Raises
    ------
    InputError
        For any error preprocessing reports, an OME-Zarr image or an empty experiment.
    """
    root = Path(os.path.realpath(root))
    found = preprocessing.discover_experiment(root)
    errors = [issue for issue in found.issues if issue.is_error]
    if errors:
        raise InputError(" | ".join(_describe(issue) for issue in errors))
    rows = []
    for leaf in found.leaves:
        for relative in leaf.images:
            name = PurePosixPath(relative).name
            if not name.lower().endswith(READ_SUFFIXES):
                raise InputError(
                    f"unsupported_image: {relative} is not a TIFF file (OME-Zarr and "
                    "Aperio SVS are not read by this tool); export it as TIFF or OME-TIFF."
                )
            record = dict(zip(LEVELS, leaf.labels, strict=True))
            record["position_id"] = position_id(name)
            record["image_path"] = (root / relative).as_posix()
            record["source_relative_path"] = relative
            rows.append(record)
    if not rows:
        raise InputError(f"No TIFF image was found in a leaf folder of {root}.")
    table = pd.DataFrame(rows).sort_values(list(FOV_KEY)).reset_index(drop=True)
    # Warnings never block, but are shown in section 1 (for example a masks folder inside the
    # experiment, whose files would be analysed as images).
    table.attrs["discovery_warnings"] = [_describe(i) for i in found.issues if not i.is_error]
    return table


def _describe(issue: preprocessing.ValidationIssue) -> str:
    """Return one refusal line: code, message, affected paths and what to do."""
    where = f" ({', '.join(issue.paths[:5])})" if issue.paths else ""
    return f"{issue.code}: {issue.message}{where} {issue.action}".strip()
