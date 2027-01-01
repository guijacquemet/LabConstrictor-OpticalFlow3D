# Measure movement from Python

[:arrow_left: Documentation index](index.md)

**Status: experimental, first alpha.** `run_folder` reads a
[preprocessing](https://github.com/CellMigrationLab/morphobricks-preprocessing) run of movies, and
writes one table with one row for each field. That table goes to
[MorphoCoverage](https://github.com/CellMigrationLab/MorphoCoverage). It is the calculation of the
notebook, with the same values.

## What you need

- This program in Python 3.11:
  [installation from the repository](getting_started.md#option-3-python-from-the-repository), without
  its two `jupyter` lines.
- A preprocessing run of movies (T, Y, X) or movies of Z-stacks (T, Z, Y, X). Keep the Z-stacks:
  `plan_preprocessing(folder, keep_z_stacks=True)`.
- **At least 7 time points in each movie.** Each value uses 7 of them, so the first 3 and the last 3
  give no value.
- **The time step in the image headers.** Without it, speeds are in pixels per frame, and the column
  names say so. A number without a unit, in an ImageJ file, is read as seconds (ImageJ's own rule): a
  movie taken every 2 minutes and saved as `2` gives speeds 60 times too high.
- **The same time between all time points.** The stated time step is used for the whole movie. When
  the real times are uneven and in the file, preprocessing's `discovery_report.txt` says "frames not
  regular".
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
| `report_findings.json` | | what preprocessing found (damaged movies left out, dark time points, a picture that moves, ...), for MorphoCoverage |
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

**Noise alone gives a speed.** In a drawn movie without any cell the speed was 0.07 µm per minute
(0.3 pixels per time point), and no column says "nothing there". Look at the movie, and compare
`qc_reliability_median`: how clear the pattern is that the calculation follows, higher is clearer. It
was 16 with noise only and about 1480 with cells (both with an intensity limit). It depends on brightness and contrast, so compare
it only between movies taken with the same settings; there is no limit that fits all.

The `qc_` columns are checks, not results: compare them between conditions before you read a
difference in speed. Larger cells (`qc_object_mean_voxels`, the mean size of the bright objects;
cells that touch count as one) or a movie that gets brighter
(`qc_brightness_change_per_frame`) can look like faster movement. `qc_reliable_fraction` is the
share of the region that was measured, and stays near 0.1 with the default settings.

**A jump of the stage is measured as movement.** Still cells that jumped 12 pixels once in 15 time
points had a speed of 0.11 µm per minute, like moving cells. Preprocessing's report names the movies
whose picture moves by 8 % of its side or more; a smaller jump is not named, so play the movies.

**Black time points** (every pixel is 0, often a missed picture) are counted in
`qc_black_time_points`, with a warning. Nothing is left out: such a time point has speed 0 in the
average, or no value with an intensity limit, and the time points near it look too fast. In a drawn
movie one black time point of 15 made the average speed 1.6 to 1.9 times too high. In
`fields_over_time.csv`, `qc_black_time_points_used` says which values used one.
`qc_time_points_measured` is the number of time points with a speed.

## What the speeds are

- **2D calculation, cells moving together: close to the true speed** on drawn movies (90 to 96 %).
- **2D calculation, touching cells moving in all directions: too slow** (52 to 93 %, 73 % on
  average), probably because opposite movements cancel where cells overlap. So a change from
  disordered to common movement also looks like faster movement: in one drawn experiment the true
  difference was 1.9 times, and the measured one 2.5 times. Read the speed with
  `xy_angular_dispersion` and the coherence.
- **3D calculation: not the true speed** (67 to 82 %), and the share depends on the size of the
  cells. Compare conditions; do not quote the speed itself.
- **A Z-stack with few slices** (under 19 with the default smoothing) in the 3D calculation gives a
  warning: movement in depth is then uncertain.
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
