"""Retrospective alerts that cite the activity and comparison that triggered them."""

ACTIONS = {
    "bowl_interaction": ("Something at the feeding area may have drawn attention.",
                         "Check the feeding schedule and inspect the area around the bowl."),
    "surface_scratching": ("A surface or nearby object may have drawn the dog's attention.",
                           "Inspect the pictured surface and any nearby objects. If a bowl is in view, check the feeding schedule."),
    "window_attention": ("Something outside may have drawn the dog's attention.",
                         "Check for visible activity outside the window near the recorded time."),
    "entrance_attention": ("Activity outside may have drawn the dog's attention. A regular arrival is another possibility if the timing fits.",
                           "Review nearby footage and compare the recorded time with arrivals or activity outside the door."),
    "jumping": ("The jump may have been part of play or a response to something in view.",
                "Review the moments before the jump and check where the dog lands."),
    "pacing": ("Something in the area or a change in routine may have prompted repeated movement.",
               "Review nearby footage and check what changed in that space and time window."),
    "chewing": ("A reachable object may have attracted attention.",
                "Check the pictured object and move it if it is unsafe to chew."),
    "possible_elimination": ("The visible posture may have another explanation.",
                             "Inspect the area and review a clearer segment before drawing a conclusion."),
}
DEFAULT_ACTION = ("Something in the surroundings or the activity schedule may have changed.",
                  "Review the cited frames and compare the same area and time window in the next recording.")


def interpretation(event):
    if (event["activity"] == "surface_scratching" and event["region"] == "feeding_area"
            and any("bowl" in item.casefold() for item in event["objects"])):
        return ("The dog may have been investigating the feeding area or looking for food.",
                "Check whether the scheduled meal was served and inspect the floor and bowl area.")
    return ACTIONS.get(event["activity"], DEFAULT_ACTION)


def alerts_for(recording, dog, events, comparison):
    decisions = {item["event_no"]: item for item in comparison["comparisons"] if item["status"] == "unusual"}
    alerts = []
    latest = {}
    for event in events:
        decision = decisions.get(event["event_no"])
        if decision is None or event["activity"] == "standing_still":
            continue
        key = (event["activity"], event["region"], decision["time_window"])
        previous = latest.get(key)
        if previous and event["start_seconds"] - previous["last_sample_seconds"] <= 30:
            previous["event_numbers"].append(event["event_no"])
            previous["visual_evidence"].extend(event["evidence"])
            previous["observed_events"].append(event["description"])
            previous["observations_uncertainty"].append(event["uncertainty"])
            previous["last_sample_seconds"] = event["end_seconds"]
            continue
        hypothesis, action = interpretation(event)
        alert = {
            "kind": "simulated_retrospective_finding" if recording["origin"] == "simulated" else "retrospective_finding",
            "dog": dog["name"], "activity": event["activity"], "region": event["region"],
            "first_sample_seconds": event["start_seconds"], "last_sample_seconds": event["end_seconds"],
            "observed_at": event["observed_at"], "event_numbers": [event["event_no"]],
            "observed_events": [event["description"]], "visual_evidence": list(event["evidence"]),
            "why": decision["reason"], "historical_evidence": decision,
            "hypothesis": hypothesis, "suggested_action": action,
            "observations_uncertainty": [event["uncertainty"]],
            "uncertainty": "The comparison uses sparse prior samples. Events may have occurred in unsampled time.",
        }
        alerts.append(alert)
        latest[key] = alert
    return alerts
