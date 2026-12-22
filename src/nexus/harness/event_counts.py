"""Bounded CSV projections. An event id is a local uniqueness check, never a model input."""
from collections import Counter
import csv
import gzip
import hashlib
import io
import re
import zlib

from pydantic import Field, PrivateAttr, StrictInt, model_serializer, model_validator

from ..contracts import Contract, Name, Snapshot, SourceField
from ..sources import DEFAULT_LIMITS
from ..store import digest


class EventClock(Contract):
    """Only approved prefixes of a declared clock, measured in integral minutes."""
    offset_minutes: str = Field(min_length=1,max_length=256)
    anchor: str = Field(min_length=2,max_length=48)
    allowed_minutes: tuple[StrictInt, ...] = Field(min_length=1,max_length=6)

    @model_validator(mode="after")
    def bounded(self):
        if (not re.fullmatch(r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9 _-]+", self.anchor)
                or self.anchor != self.anchor.strip()
                or any(not 1 <= t <= 525600 for t in self.allowed_minutes)
                or len(set(self.allowed_minutes)) != len(self.allowed_minutes)):
            raise ValueError("Provide a distinct list of approved minute windows and an explicit anchor.")
        return self


class EventCount(Contract):
    event_id: str = Field(min_length=1, max_length=256)
    output: Name
    clock: EventClock | None = None

    @model_serializer(mode="wrap")
    def serialize(self,handler):
        value=handler(self)
        if self.clock is None:
            value.pop("clock",None)
        return value


class TimedEvents(Snapshot):
    """Per-group counters only. No offsets or event ids in snapshots or model inputs."""
    _prefixes: dict = PrivateAttr(default_factory=dict)
    _origin: str = PrivateAttr(default="")


MAX_EVENTS = 500_000
MAX_LINE = 256 * 1024


def _lines(stream, limit):
    first = True
    while line := stream.readline(min(limit, MAX_LINE) + 1):
        if len(line) > limit or len(line) > MAX_LINE:
            raise ValueError("CSV exceeds the byte or line limit.")
        limit -= len(line)
        yield line.decode("utf-8-sig" if first else "utf-8")
        first = False


def _input(path, limit):
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("CSV file exceeds the byte limit.")
    stream = io.BytesIO(raw)
    if path.suffix.lower() == ".gz":
        stream = gzip.GzipFile(fileobj=stream)
    return stream, hashlib.sha256(raw).hexdigest()


def project_csv(path, role, spec, *, limits=DEFAULT_LIMITS):
    """Read one bounded snapshot, validate before yielding any row, keep identifiers verbatim."""
    count = spec.event_count
    keys = list(spec.primary if count else spec.columns)
    physical = [spec.headers.get(k, k) for k in keys]
    clock = count.clock if count else None
    if count:
        physical.append(count.event_id)
    prefixes = {}
    if clock:
        physical.append(clock.offset_minutes)
        prefixes = {minute:Counter() for minute in clock.allowed_minutes}
    if len(set(physical)) != len(physical):
        raise ValueError("Duplicate source column.")
    kind = "tsv" if path.name.lower().removesuffix(".gz").endswith(".tsv") else "csv"
    stream, sha = _input(path, limits.max_file_bytes)
    rows, groups, seen = [], Counter(), set()
    try:
        with stream:
            reader = csv.reader(_lines(stream, limits.max_file_bytes),
                                delimiter="\t" if kind == "tsv" else ",", strict=True)
            header = next(reader, [])
            if (not header or len(header) > limits.max_fields or any(not h.strip() for h in header)
                    or len({h.casefold() for h in header}) != len(header)
                    or not set(physical) <= set(header)):
                raise ValueError("Missing, ambiguous or invalid CSV header.")
            if count and count.output.casefold() in {h.casefold() for h in header}:
                raise ValueError("An event count cannot shadow a physical column.")
            indices = [header.index(h) for h in physical]
            for record in reader:
                if len(record) != len(header):
                    raise ValueError("Ragged CSV record.")
                values = tuple(record[i] for i in indices)
                if not count:
                    if len(rows) >= limits.max_records:
                        raise ValueError("CSV row limit exceeded.")
                    rows.append({"data":dict(zip(keys, values, strict=True))})
                    continue
                if len(seen) >= MAX_EVENTS:
                    raise ValueError("Event limit exceeded.")
                if any(not v or v != v.strip() or len(v) > 256 for v in values):
                    raise ValueError("Empty, padded or oversized event or group id.")
                if clock:
                    tick=values[-1]
                    if not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,9})",tick):
                        raise ValueError("Expected an integer minute offset for every event.")
                    offset=int(tick)
                    values=values[:-1]
                if values[-1] in seen:
                    raise ValueError("Event id is not unique across the file.")
                seen.add(values[-1])
                key=values[:-1]
                groups[key] += 1
                if len(groups) > limits.max_records:
                    raise ValueError("CSV group limit exceeded.")
                if clock and offset>=0:
                    for end,bucket in prefixes.items():
                        if offset < end:
                            bucket[key] += 1
    except (OSError, zlib.error, EOFError, csv.Error, UnicodeError):
        raise ValueError("Invalid CSV encoding, syntax or compression.") from None
    fields = {k: SourceField(path=(k,), type="text", namespace=spec.columns[k]) for k in keys}
    if count:
        fields[count.output] = SourceField(path=(count.output,), type="integer")
        rows = [{"data": {**dict(zip(keys, group, strict=True)), count.output: n}}
                for group, n in groups.items()]
    if not rows:
        raise ValueError("Empty CSV projection.")
    resource = digest(["csv-projection-v1", sha, keys, physical, count.output if count else None])
    if clock:
        fingerprint=digest(["clocked-event-count-v1",resource,clock.model_dump(mode="json")])
        table=TimedEvents(source=role,connector=kind,resource=fingerprint,fields=fields,records=rows)
        table._prefixes=prefixes
        table._origin=digest([fingerprint,clock.model_dump(mode="json"),keys,count.output])
        return table
    return Snapshot(source=role, connector=kind, resource=resource, fields=fields, records=rows)


def projection(spec):
    count = getattr(spec, "event_count", None)
    if not count:
        return {}
    return {"event_count":{"output":count.output, "grouped_by":list(spec.primary),
                           "basis":"one per verified unique event; sum counts across groups"}}
