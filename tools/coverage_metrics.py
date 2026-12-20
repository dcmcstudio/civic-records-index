"""Offline coverage accounting for a known official meeting calendar.
Does not discover, verify, publish or delete records.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Iterable


class Availability(str, Enum):
    INDEXED = "indexed"
    SOURCE_AVAILABLE = "source_available_not_indexed"
    PENDING = "pending"
    SOURCE_ABSENT = "source_absent_confirmed"
    UNKNOWN = "unknown"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True)
class MeetingCoverage:
    meeting_id: str
    meeting_date: date
    cancelled: bool
    agenda: Availability
    minutes: Availability
    transcript: Availability


def summarize_coverage(meetings: Iterable[MeetingCoverage], *, start: date, as_of: date) -> dict:
    """Count due or held noncancelled meetings in an inclusive window.

    Date alone does not establish occurrence. Callers supply stable identities
    and evidence-backed availability. Unknowns remain in the denominator; only
    explicitly out-of-scope records are excluded per type. No freshness inferred.
    """
    if type(start) is not date or type(as_of) is not date or start > as_of:
        raise ValueError("invalid coverage date window")
    seen = set()
    excluded = Counter()
    counts = {kind: Counter() for kind in ("agenda", "minutes", "transcript")}
    included = 0
    for row in meetings:
        if not isinstance(row, MeetingCoverage):
            raise ValueError("invalid meeting coverage row")
        if (not isinstance(row.meeting_id, str) or not row.meeting_id.strip()
                or row.meeting_id != row.meeting_id.strip()):
            raise ValueError("invalid meeting identity")
        if row.meeting_id in seen:
            raise ValueError("duplicate meeting identity")
        seen.add(row.meeting_id)
        if type(row.meeting_date) is not date or type(row.cancelled) is not bool:
            raise ValueError("invalid date or cancellation flag")
        if any(not isinstance(getattr(row, kind), Availability) for kind in counts):
            raise ValueError("invalid availability")
        if row.meeting_date < start or row.meeting_date > as_of:
            excluded["outside_window"] += 1
            continue
        if row.cancelled:
            excluded["cancelled"] += 1
            continue
        included += 1
        for kind, counter in counts.items():
            counter[getattr(row, kind)] += 1

    records = {}
    for kind, counter in counts.items():
        denominator = included - counter[Availability.OUT_OF_SCOPE]
        indexed = counter[Availability.INDEXED]
        records[kind] = {
            "indexed": indexed,
            "eligible": denominator,
            "coverage_percent": (round(indexed * 100 / denominator, 2)
                                 if denominator else None),
            "states": {state.value: counter[state] for state in Availability},
        }
    return {
        "start": start.isoformat(),
        "as_of": as_of.isoformat(),
        "calendar_meetings_due_or_held": included,
        "excluded": dict(excluded),
        "records": records,
    }
