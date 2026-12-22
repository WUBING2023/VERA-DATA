"""Bind the portable AutoDC inference to the original scoped solver before isolation.

This process runs in the solver directory pinned by clean.paths. The original
restricted_worker installs the same deny probes and the same OpenRefine boundary.
"""
import json
from pathlib import Path
import sys


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from nexus.algorithms import autoclean
    sys.path.insert(0, str(Path.cwd()))
    import cleaner
    import typed_repairs
    import autodc_scope_worker as original
    taps = {}
    for library, names in ((cleaner, ("tidy_number","profile_operations","category_edits","skeleton","replacements")),
                           (typed_repairs, ("select_type","date_value","date_order","numeric_unit"))):
        for name in names:
            def traced(*args, _key=name, _func=getattr(autoclean,name), **kw):
                taps[_key] = taps.get(_key,0)+1
                return _func(*args, **kw)
            setattr(library,name,traced)
    original.cleanroom_solve.solve = original.solve
    original.restricted_worker(Path(sys.argv[1]), sys.argv[2:])
    if len(sys.argv)==2:
        print("shared_clean_functions " + json.dumps(taps,sort_keys=True),flush=True)


if __name__=="__main__":
    main()
