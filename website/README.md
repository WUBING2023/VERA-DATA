# VERA-DATA project page

Open [index.html](index.html) directly in a browser. The static page needs no installation, model service, remote assets or access to the workspace. It can also be served from a project subdirectory. Publish only `index.html`, `style.css`, `explore.js` and `evidence.js` together.

The page reads a checked-in snapshot of [the report arithmetic](../vera_data/scores.py) and [NYC taxi aggregates](../docs/taxi-result.json). The field swap transposes the selected entries. The published run used a fixed plan. The hero graphic illustrates lineage schematically.

With Python 3.11+ from the repository root, verify the snapshot with `python -m website.export --check`. To refresh after a reviewed source change, run `python -m website.export` and review the diff, including the descriptions in `explore.js`. Check all eight result rows and the direction swap at phone and desktop widths.
