"""OpticalFlow3D Profiler: nuclear-motion profiles from 3D optical flow.

The numerical engine is the unchanged OpticalFlow3D implementation in ``_upstream``.
:func:`run_folder` measures a preprocessing run from Python: one table with one row for each field.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:  # the installed release version (setup.py, set at every release by bump_version.py)
    __version__ = version("opticalflow3d_profiler")
except PackageNotFoundError:  # a source checkout that is not installed
    __version__ = "0+unknown"

from .entry import run_folder  # noqa: E402 (the modules it needs read __version__)

__all__ = ["__version__", "run_folder"]
