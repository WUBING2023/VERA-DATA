"""Offline integrity checks. A matching digest is not an official ranking or signature."""
from pathlib import Path

from . import file_map, pinned, read, require, sha


def verify(root, profile):
    """Verify against an existing recording; do not import a solver or run a judge."""
    root = Path(root).resolve(strict=True)
    archive = root/"recheck.json"
    seal = {}
    if archive.is_file():
        require(not (root/"seal.json").exists() and not (root/"score.json").exists(),
                "Mixed new and historical results")
        record = read(archive)
        require(record["archive_only"] and record["calls"] == 0, "Invalid historical recheck")
        kind = "historical_regrade"
        marker = archive
    else:
        marker = root/"score.json"
        record = read(marker)
        seal = read(pinned(root/"seal.json", record["seal_sha256"]))
        require(all(seal[k] == record[k] for k in ("profile", "benchmark", "case"))
                and seal["engine"] == record["solver_engine"], "Mixed trials")
        require(seal["predictions"] and file_map(root/"predictions") == seal["predictions"],
                "Prediction digest mismatch")
        if "calls_sha256" in seal:
            require(seal["calls_sha256"] == file_map(root/"calls"), "Trial trace digest mismatch")
        elif seal["live"]:
            # Older local trials did not hash all transcripts. Do not grant export eligibility.
            require((root/"calls").is_dir(), "Missing historical trial logs")
        kind = "live" if seal["live"] else seal["mode"]
    require(record["profile"] == profile and record["submitted"] is False, "Wrong profile or state")
    folder = record.get("scoring_dir", "scoring")
    require(folder == "scoring" or (folder.startswith("scoring-") and folder[8:].isdigit()), "Bad scoring path")
    require(record["scores"] and file_map(root/folder) == record["scores"], "Score digest mismatch")
    return dict(verified=True, profile=profile, case=record["case"], mode=kind, score_sha256=sha(marker),
                historical=kind == "historical_regrade",
                checked_transcripts=kind == "live" and "calls_sha256" in seal,
                submitted=False)
