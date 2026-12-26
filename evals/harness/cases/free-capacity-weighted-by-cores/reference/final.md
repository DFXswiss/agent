The free capacity is now the average of the devices' free shares, weighted by their CPU cores, in the chart and on the tile.

- `capacity/formula.py`: `total_free` takes the samples of a step and holds the one formula, null for unknown or non-positive cores.
- `capacity/chart.py` and `capacity/tile.py`: both call it; the tile had its own copy of the product.
- `capacity/texts.py` (both languages) and `docs/capacity.md`: they explain the average.
- `tests/test_capacity.py`: a test with 8 and 24 cores, and one device without a number of cores.

Decision: the tile no longer computes anything itself, because CONTRIBUTING.md asks for one formula per figure.

Pushed to `free-capacity-average` as commit `2222222222222222222222222222222222222222`; no pull request opened.
