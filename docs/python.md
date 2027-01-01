# Measure movement from Python

[:arrow_left: Documentation index](index.md)

**Status: experimental, first alpha.** `run_folder` reads a
[preprocessing](https://github.com/CellMigrationLab/morphobricks-preprocessing) run of movies, and
writes one table with one row for each field. That table goes to
[MorphoCoverage](https://github.com/CellMigrationLab/MorphoCoverage). It is the calculation of the
notebook, with the same values.

## What you need

- A preprocessing run of movies (T, Y, X) or movies of Z-stacks (T, Z, Y, X). Keep the Z-stacks:
  `plan_preprocessing(folder, keep_z_stacks=True)`.
- **At least 7 time points in each movie.** Each value uses 7 of them, so the first 3 and the last 3
  give no value.
- **The time step in the image headers.** Without it, speeds are in pixels per frame, and the column
  names say so. It is never guessed.
- Cells that move less than about 2 pixels between two time points. Faster movement is
  underestimated.

## Your first analysis

```python
from opticalflow3d_profiler import run_folder

settings = {"entry": {"intensity_limit": 300}}  # measure where the image is brighter than this
run_folder("my_movies_MorphoBricks_Preprocessing", check=True, settings=settings)  # checks only
result = run_folder("my_movies_MorphoBricks_Preprocessing", settings=settings)
print(result.output)  # open fields.csv
```

Give an `intensity_limit` between the background and the cells. Without one the whole image is
measured, the background included, and the cell size check is empty.

## The files

| File | One row | Use |
|---|---|---|
| `fields.csv` | one field, averaged over time | give this one to MorphoCoverage |
| `fields_over_time.csv` | one field and time point | curves; time points are never repeats |
| `undefined_values.csv` | one empty value | why it is empty |
| `failed_images.csv` | one movie | why it could not be measured |
| `columns.json` | | what each column means, and its unit |
| `settings_used.toml`, `morphobricks_entry.json` | | the settings and the record of the run |

## The measures

Column names are `channel__region__measure`. The region is `Foreground` with an intensity limit,
and `whole` without one.

| Question | Measure |
|---|---|
| Do cells move faster? | `speed_xy_median_um_per_min` |
| Does the whole field move together? | `coherence_xy_global`: 0, no common direction; 1, all the same way |
| Do neighbours move together? | `coherence_xy_local` |
| One way or all ways? | `xy_angular_dispersion`: 0, one direction; 1, all directions |
| Do some areas move more than others? | `regional_speed_cv`; areas of `area_size_px` pixels, at least 2 must fit |
| Do they move in depth? | `experimental_vz_mean_um_per_min`, only with `depth_speed = true` |

The `qc_` columns are checks, not results: compare them between conditions before you read a
difference in speed. Larger cells (`qc_object_mean_voxels`, the mean size of the bright objects;
cells that touch count as one) or a movie that gets brighter
(`qc_brightness_change_per_frame`) can look like faster movement. `qc_reliable_fraction` is the
share of the region that was measured, and stays near 0.1 with the default settings.

## What the speeds are

- **2D calculation, cells moving together: close to the true speed** on drawn movies (90 to 96 %).
- **2D calculation, touching cells moving in all directions: too slow** (52 to 93 %, 73 % on
  average), probably because opposite movements cancel where cells overlap. So a change from
  disordered to common movement also looks like faster movement: in one drawn experiment the true
  difference was 1.9 times, and the measured one 2.5 times. Read the speed with
  `xy_angular_dispersion` and the coherence.
- **3D calculation: not the true speed** (67 to 82 %), and the share depends on the size of the
  cells. Compare conditions; do not quote the speed itself.
- `calculation = "auto"` uses 2D for movies without Z and when the slices are more than 3 pixel
  sizes apart, else 3D. `qc_calculation` says which one was used.

Every setting is explained in
[`defaults.toml`](../src/opticalflow3d_profiler/defaults.toml). The limits of the method are in
[Validation](validation.md).

## Give the table to MorphoCoverage

```toml
# movement.toml
[entry]
aim = "population"
observation_unit = "field"
features = [
  "DNA__Foreground__speed_xy_median_um_per_min",
  "DNA__Foreground__coherence_xy_global",
  "DNA__Foreground__xy_angular_dispersion",
  "DNA__Foreground__regional_speed_cv",
]
readout = "DNA__Foreground__speed_xy_median_um_per_min"
control = {condition = "ctrl"}
fovs = "fields.csv"
```

MorphoCoverage has its own installation: use an environment of its own, as this program still needs
an older version for its notebook.

```bash
morphocoverage run my_movies_MorphoBricks_Preprocessing__opticalflow3d_profiler/fields.csv --settings movement.toml --output movement_report
```
