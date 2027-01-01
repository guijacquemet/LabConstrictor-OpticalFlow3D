"""Drawn movies with a known movement: the two sets every check of the values uses.

``thin``: thin slices far apart (0.3 µm pixels, 1.5 µm between slices, 10 min), so the flow is
calculated slice by slice (2D). ``deep``: 0.65 µm pixels, 1.3 µm between slices, 1 min, so it is
calculated in 3D. Each set has two conditions; each nucleus moves within 10° of one direction.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import tifffile
from opticalflow3d_profiler.config import Calibration
from opticalflow3d_profiler.synthetic import SyntheticMovie, render

SPEED_BY_REPEAT = {1: 0.95, 2: 1.0, 3: 1.05}
"""The repeats differ a little: day 1 is 5 % slower than stated, day 3 is 5 % faster."""


@dataclass(frozen=True)
class DrawnSet:
    """One set of movies: its pixel sizes, its size and the movement of each condition."""

    pixel_um: float
    slice_um: float
    interval_min: float
    shape: tuple[int, int, int, int]
    sigma_xy: float
    sigma_z: float
    velocities: dict[str, tuple[float, float, float]]  # condition -> (vz, vy, vx), per frame

    @property
    def calibration(self) -> Calibration:
        """Return the true pixel sizes and time step."""
        return Calibration(
            self.pixel_um, self.pixel_um, self.slice_um, self.interval_min, source="drawn"
        )


SETS = {
    "thin": DrawnSet(
        0.3, 1.5, 10.0, (9, 7, 128, 128), 7.0, 1.4,
        {"slow": (0.0, 0.3, 0.0), "fast": (0.0, 0.0, 0.8)},
    ),
    "deep": DrawnSet(
        0.65, 1.3, 1.0, (9, 15, 96, 96), 5.0, 2.5,
        {"flat": (0.0, 0.0, 0.5), "rising": (0.2, 0.0, 0.5)},
    ),
}  # fmt: skip


def movie(name: str, condition: str, repeat: int = 2, seed: int = 1) -> SyntheticMovie:
    """Return one movie of a set."""
    drawn = SETS[name]
    factor = SPEED_BY_REPEAT[repeat]
    return SyntheticMovie(
        shape=drawn.shape,
        n_nuclei=16,
        velocity=tuple(v * factor for v in drawn.velocities[condition]),
        direction_spread_deg=20,
        sigma_xy=drawn.sigma_xy,
        sigma_z=drawn.sigma_z,
        noise_sd=15,
        seed=seed,
    )


def write_movie(path: Path, name: str, drawn: SyntheticMovie, time_step: bool = True) -> None:
    """Write one movie as an ImageJ TIFF with its pixel sizes (and its time step)."""
    sizes = SETS[name]
    metadata = {"axes": "TZYX", "spacing": sizes.slice_um, "unit": "um"}
    if time_step:
        metadata |= {"finterval": sizes.interval_min * 60, "tunit": "sec"}
    path.parent.mkdir(parents=True, exist_ok=True)
    resolution = (1 / sizes.pixel_um, 1 / sizes.pixel_um)
    tifffile.imwrite(path, render(drawn), imagej=True, metadata=metadata, resolution=resolution)


def write_experiment(root: Path, name: str, repeats: int = 3, fields: int = 2) -> Path:
    """Write ``<root>/<condition>/day<n>/field<n>.tif`` for a whole set; return ``root``."""
    seed = 0
    for condition in SETS[name].velocities:
        for repeat in range(1, repeats + 1):
            for field in range(1, fields + 1):
                seed += 1
                path = root / condition / f"day{repeat}" / f"field{field}.tif"
                write_movie(path, name, movie(name, condition, repeat, seed))
    return root
