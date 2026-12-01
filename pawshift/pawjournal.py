"""Build a recording summary directly from persisted facts and alert rules."""

from datetime import datetime
from zoneinfo import ZoneInfo


def human(value):
    return value.replace("_", " ")


def offset(seconds):
    minutes, remainder = divmod(seconds, 60)
    return f"{int(minutes):02d}:{remainder:05.2f}"


def clock_time(value, timezone):
    if not value:
        return "Recording time unverified"
    return datetime.fromisoformat(value).astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M:%S %Z")


def event_time(observed_at, time_offset, timezone):
    if observed_at:
        return f"{clock_time(observed_at, timezone)} · Clip {offset(time_offset)}"
    return f"Clip {offset(time_offset)}"


def coverage_text(recording, coverage):
    if recording["origin"] == "simulated":
        return f"{coverage['scripted_frame_references']} fictional frame references. No video was analyzed."
    return (f"Reviewed {coverage['analyzed_frames']} frames in {coverage['analyzed_windows']} of "
            f"{coverage['planned_windows']} planned sampling windows. Other moments may have been missed.")


def make_report(dog, recording, coverage, events, comparison, alerts):
    identified = [event for event in events if event["activity"] != "unknown"]
    unusual_ids = {number for alert in alerts for number in alert["event_numbers"]}
    activities = list(dict.fromkeys(human(event["activity"]) for event in identified
                                    if event["activity"] not in {"standing_still", "other"}
                                    and event["strength"] != "limited"))
    other = [event["description"].strip().rstrip(".") for event in identified
             if event["activity"] == "other" and event["strength"] != "limited"]
    ordinary = [event["event_no"] for event in identified
                if event["event_no"] not in unusual_ids and event["strength"] != "limited"]
    possible = [event for event in identified if event["strength"] == "limited"]
    if activities:
        summary = f"The sampled footage of {dog['name']} showed {', '.join(activities)}."
    elif other:
        summary = f"Visible behavior in {dog['name']}'s recording."
    elif identified:
        summary = f"The dog was visible in the sampled footage of {dog['name']}. A specific activity was harder to establish."
    else:
        summary = f"The sampled footage did not establish a specific activity for {dog['name']}."
    if possible:
        summary += f" {len(possible)} observation(s) had limited evidence."
    if other:
        summary += " " + ". ".join(dict.fromkeys(other)) + "."
    details = [event["description"].strip().rstrip(".") for event in identified
               if event["activity"] not in {"standing_still", "other"} and event["strength"] != "limited"]
    if details:
        summary += " " + ". ".join(list(dict.fromkeys(details))[:2]) + "."
    recommendations = list(dict.fromkeys(alert["suggested_action"] for alert in alerts))
    if not recommendations:
        if comparison["status"] == "insufficient_history":
            recommendations.append("To establish a routine, save recordings of this dog from the same camera and comparable conditions on different days, with verified recording times.")
        else:
            recommendations.append("Keep recording this camera view at comparable times so the routine can be checked over more days.")
    if alerts:
        checks = []
        for alert in alerts:
            area = human(alert["region"])
            if alert["observed_at"]:
                local = datetime.fromisoformat(alert["observed_at"]).astimezone(ZoneInfo(recording["timezone"]))
                area += f" around {local.strftime('%H:%M')}"
            checks.append(area)
        tomorrow = f"Observe {' and '.join(dict.fromkeys(checks))} in the next recording and see whether the activity recurs."
    else:
        relevant = next((event for event in identified
                         if event["strength"] != "limited" and event["activity"] != "standing_still"), None)
        where = relevant["location"].strip().rstrip(".") if relevant else ""
        if relevant and where:
            tomorrow = f"Check whether {human(relevant['activity'])} recurs in the same area ({where}). Confirm the recording start time."
        elif recording["origin"] == "real_public_video":
            tomorrow = "Use a dated recording from your own dog's usual camera view to start learning their routine."
        else:
            tomorrow = "Record the dog's usual activity in the same camera view and confirm the recording start time."
    limitations = [
        "Only the listed frame timestamps were inspected. Activity between samples, total activity duration, audio, intent and health cannot be established.",
        "Dog identity and recording time are supplied by the owner. Frame timestamps are estimates from the reported frame rate.",
        "Visual descriptions and evidence strength are model interpretations. Check the cited frames when a result matters.",
    ]
    if coverage["failed_windows"] or coverage["missing_frames"]:
        limitations.append("Some planned observations were unavailable because of decoding or inference errors.")
    if recording["origin"] == "simulated":
        limitations.insert(0, "SIMULATED DEMONSTRATION. All recording events and historical dates in this result are fictional.")
    if comparison.get("example_time"):
        limitations.insert(0, "The example routine uses fictional prior days. The observations come from the uploaded video.")
    timeline = [
        {"event_no": event["event_no"], "start_seconds": event["start_seconds"],
         "end_seconds": event["end_seconds"], "activity": event["activity"],
         "description": event["description"], "location": event["location"],
         "strength": event["strength"], "unusual": event["event_no"] in unusual_ids}
        for event in events
    ]
    return {
        "title": "Simulated recording summary" if recording["origin"] == "simulated" else "Recording summary",
        "summary": summary, "period": {
            "duration_seconds": coverage["duration_seconds"],
            "started_at": clock_time(recording["recorded_at"], recording["timezone"]),
            "ended_at": clock_time(recording["ended_at"], recording["timezone"]) if recording["ended_at"] else None,
        },
        "coverage": coverage, "timeline": timeline, "ordinary_event_numbers": ordinary,
        "unusual_event_numbers": sorted(unusual_ids), "comparison": comparison["reason"],
        "recommendations": recommendations, "tomorrow": tomorrow, "limitations": limitations,
    }


def markdown(result):
    report = result["report"]
    coverage = report["coverage"]
    period = report["period"]
    time_range = f" through {period['ended_at']}" if period["ended_at"] else ""
    recording = result["recording"]
    lines = [
        f"# {report['title']} · {result['dog']['name']}", "",
        report["summary"], "",
        f"{period['started_at']}{time_range}. Video length {offset(period['duration_seconds'])}. "
        + coverage_text(recording, coverage), "",
        "## Timeline", "",
    ]
    for event in result["events"]:
        mark = " · unusual in sampled history" if event["event_no"] in report["unusual_event_numbers"] else ""
        description = event["description"].rstrip(".")
        location = f" Area · {event['location'].rstrip('.')}." if event["location"] else ""
        objects = f" Objects · {', '.join(human(item) for item in event['objects'])}." if event["objects"] else ""
        time = event_time(event["observed_at"], event["start_seconds"], recording["timezone"])
        lines.append(f"- **{time} · {human(event['activity'])}{mark}** "
                     f"{description} ({event['strength']} evidence).{location}{objects}")
        lines.extend(f"  - {offset(cue['timestamp_seconds'])} · {cue['cue']}" for cue in event["evidence"])
        if event["uncertainty"].strip().casefold() not in {"", "no", "none", "unknown"}:
            lines.append(f"  - Uncertainty · {event['uncertainty']}")
    if not result["events"]:
        lines.append("No dog activity could be described from the available samples.")
    ordinary = ", ".join(str(number) for number in report["ordinary_event_numbers"]) or "none established"
    lines.extend(["", "## Routine comparison", "", report["comparison"],
                  f"Observed event numbers without a flagged deviation · {ordinary}."])
    lines.extend(f"- Event {item['event_no']} · {item['reason']}" for item in result["comparison"]["comparisons"])
    lines.extend(["", "## Retrospective findings", ""])
    if not result["alerts"]:
        if result["comparison"]["status"] == "insufficient_history":
            lines.append("Routine comparison pending. " + result["comparison"]["reason"])
        else:
            lines.append("No unusual events were supported among the observations that could be compared.")
    for alert in result["alerts"]:
        local = event_time(alert["observed_at"], alert["first_sample_seconds"], result["recording"]["timezone"])
        lines.extend([
            f"- **{local} · {human(alert['activity'])}**",
            f"  - {alert['why']}",
            f"  - Possible explanation · {alert['hypothesis']}",
            f"  - Suggested action · {alert['suggested_action']}",
            f"  - {alert['uncertainty']}",
        ])
    lines.extend(["", "## Recommendations", ""])
    lines.extend(f"- {item}" for item in report["recommendations"])
    lines.extend(["", f"**Tomorrow** · {report['tomorrow']}", "", "## Limitations", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"
