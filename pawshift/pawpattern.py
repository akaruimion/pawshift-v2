"""Conservative empirical comparisons within comparable camera sessions."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MIN_DAYS = 3
RARE_FRACTION = 0.20
EXCLUDED_ACTIVITIES = {"unknown", "other"}
BUCKETS = (
    "00:00–05:59", "06:00–11:59", "12:00–17:59", "18:00–23:59",
)

# A fictional weekday reference used only for opt-in comparisons.
EXAMPLE_AREAS = {
    "rest_area": ("resting", "settling"),
    "feeding_area": ("bowl_interaction", "eating", "drinking", "sniffing"),
    "window": ("resting",),
    "entrance": ("resting", "walking"),
    "furniture": ("resting", "settling", "playing"),
    "open_floor": ("walking", "playing", "resting", "exploring"),
    "outdoors": ("walking", "playing", "exploring", "sniffing", "running"),
}


def usable(event):
    return (event["strength"] in {"moderate", "strong"}
            and event["activity"] not in EXCLUDED_ACTIVITIES
            and event["region"] != "unknown")


def local_slot(event, zone):
    local = datetime.fromisoformat(event["observed_at"]).astimezone(zone)
    return local.date().isoformat(), BUCKETS[local.hour // 6]


def compare(recording, events, history):
    if not recording["recorded_at"]:
        gating_reason = "A verified recording start time is needed for time-of-day comparison."
    elif recording["context"] == "unknown" or not recording["camera"]:
        gating_reason = "A known monitoring context and consistent camera label are needed."
    else:
        gating_reason = None
    if gating_reason:
        return {"status": "insufficient_history", "reason": gating_reason, "comparisons": [], "routine": []}

    zone = ZoneInfo(recording["timezone"])
    exposure = defaultdict(set)
    occurrences = defaultdict(set)
    recording_day = datetime.fromisoformat(recording["recorded_at"]).astimezone(zone).date().isoformat()
    for past in history:
        if not usable(past):
            continue
        day, bucket = local_slot(past, zone)
        if day >= recording_day:
            continue
        exposure[bucket, past["region"]].add(day)
        occurrences[bucket, past["region"], past["activity"]].add(day)

    routine = [
        {"time_window": bucket, "region": region, "activity": activity,
         "days_seen": len(days), "comparable_days": len(exposure[bucket, region])}
        for (bucket, region, activity), days in sorted(occurrences.items())
    ]
    comparisons = []
    for event in events:
        _, bucket = local_slot(event, zone)
        region, activity = event["region"], event["activity"]
        comparable = exposure[bucket, region]
        seen = occurrences.get((bucket, region, activity), set())
        other_slots = {
            slot: sorted(days)
            for (slot, past_region, past_activity), days in occurrences.items()
            if slot != bucket and past_region == region and past_activity == activity
        }
        locations = {
            past_region: sorted(days)
            for (slot, past_region, past_activity), days in occurrences.items()
            if slot == bucket and past_region != region and past_activity == activity
        }
        if not usable(event):
            status, reason = "insufficient_evidence", "The current activity or location is uncertain."
        elif activity == "standing_still":
            status, reason = "insufficient_evidence", "Standing still provides context. A specific behavior is needed for a finding."
        elif len(comparable) < MIN_DAYS:
            status = "insufficient_history"
            reason = f"Only {len(comparable)} of {MIN_DAYS} required prior days sampled this area in this time window."
        elif len(seen) / len(comparable) <= RARE_FRACTION:
            status = "unusual"
            reason = f"This activity appeared on {len(seen)} of {len(comparable)} prior comparable days in this area and time window."
            if other_slots:
                slots = ", ".join(f"{slot} ({len(days)} sample days)" for slot, days in sorted(other_slots.items()))
                reason += f" It was seen in this area during {slots}."
            if locations:
                areas = ", ".join(area.replace("_", " ") for area in sorted(locations))
                reason += f" In this time window it was also seen at {areas}."
        else:
            status = "consistent_with_history"
            reason = f"This activity appeared on {len(seen)} of {len(comparable)} prior comparable days in this area and time window."
        comparisons.append({
            "event_no": event["event_no"], "status": status, "reason": reason,
            "time_window": bucket, "region": region, "activity": activity,
            "comparable_dates": sorted(comparable), "matching_dates": sorted(seen),
            "other_time_windows": other_slots, "other_locations": locations,
        })

    counts = Counter(item["status"] for item in comparisons)
    status = ("unusual" if counts["unusual"] else
              "consistent_with_history" if counts["consistent_with_history"] else "insufficient_history")
    reason = {
        "unusual": "At least one observed activity was rare in comparable prior samples.",
        "consistent_with_history": "Comparable observations showed no unusual activity.",
        "insufficient_history": "The available observations and prior samples do not establish a reliable comparison.",
    }[status]
    return {"status": status, "reason": reason, "comparisons": comparisons, "routine": routine}


def compare_example(recording, events, example_time):
    """Use genuine event offsets against an explicitly fictional reference."""
    clock = datetime.strptime(example_time, "%H:%M").time()
    start = datetime(2026, 2, 8, clock.hour, clock.minute, tzinfo=timezone.utc)
    reference_recording = {**recording, "recorded_at": start.isoformat(), "timezone": "UTC",
                           "context": "alone_verified", "camera": "example"}
    projected_events = [
        {**event, "observed_at": (start + timedelta(seconds=event["start_seconds"])).isoformat()}
        for event in events
    ]
    history = []
    for days_ago in range(1, 7):
        day = start - timedelta(days=days_ago)
        for hour in (2, 8, 14, 19):
            stamp = day.replace(hour=hour, minute=0).isoformat()
            for region, ordinary in EXAMPLE_AREAS.items():
                activities = ordinary
                if hour == 19 and region in {"window", "entrance"}:
                    activities += ("window_attention" if region == "window" else "entrance_attention",)
                history.extend({"observed_at": stamp, "strength": "strong", "activity": activity,
                                "region": region} for activity in activities)
    result = compare(reference_recording, projected_events, history)
    return {**result, "example_time": example_time,
            "reason": "Example routine · Compared the real recording with six fictional prior days."}
