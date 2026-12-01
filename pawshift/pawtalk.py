"""Grounded conversational retrieval with typed intents and cited samples."""

from datetime import datetime
import re
from zoneinfo import ZoneInfo

from . import pawjournal, pawmemory

ACTIVITY_TERMS = {
    "resting": "rest|resting|nap|napping|sleep|sleeping|slept",
    "settling": "settle|settling",
    "walking": "walk|walked|walking",
    "standing_still": "standing still|stood still",
    "running": "run|ran|running",
    "jumping": "jump|jumped|jumping|jumping over",
    "playing": "play|played|playing|ball|toy",
    "bowl_interaction": "bowl|food|eat|ate|eating|drink|drank|drinking",
    "sniffing": "sniff|sniffed|sniffing",
    "exploring": "explore|explored|exploring",
    "grooming": "groom|grooming|groomed",
    "surface_scratching": "scratch|scratched|scratching",
    "window_attention": "window",
    "entrance_attention": "door|entrance",
    "pacing": "pace|paced|pacing",
    "circling": "circle|circled|circling",
    "chewing": "chew|chewed|chewing",
    "digging": "dig|dug|digging",
    "stretching": "stretch|stretched|stretching",
    "possible_elimination": "elimination|potty|urinate|poop",
}
EQUIVALENTS = {
    "bowl_interaction": {"bowl_interaction", "eating", "drinking"},
    "surface_scratching": {"surface_scratching", "self_scratching"},
}
LIMITED_FACTS = (
    r"\b(how long|duration|minutes spent|hours spent|total time|slept|sleep|asleep|napping|napped|nap|"
    r"bark\w*|whin\w*|growl\w*|sound\w*|audio|emotion\w*|anxi\w*|sad|stress\w*|happy|lonely|"
    r"miss\w* (?:me|us)|hungry|thirsty|tired|scared|health|sick|pain|diagnos\w*|"
    r"seizur\w*|injur\w*)\b"
)
INSUFFICIENT = "The selected samples cannot establish that. They cover visible behavior at specific frame times."


def activity_in(question):
    return next((activity for activity, terms in ACTIVITY_TERMS.items()
                 if re.search(rf"\b(?:{terms})\b", question)), None)


def activity_matches(event, activity):
    return activity is None or event["activity"] in EQUIVALENTS.get(activity, {activity})


def cite(result, event):
    time = event["observed_at"]
    return {
        "recording_id": result["recording"]["recording_id"],
        "source": result["recording"]["source_video"], "event_no": event["event_no"],
        "offset": pawjournal.offset(event["start_seconds"]),
        "recording_time": pawjournal.clock_time(time, result["recording"]["timezone"]) if time else None,
        "evidence": event["evidence"][:2],
    }


def scope_for(connection, dog_id, question, selected_id, previous):
    date = re.search(r"\b\d{4}-\d{2}-\d{2}\b", question)
    if date:
        scope = date.group()
    elif re.search(r"\b(across (?:all )?recordings|all recordings|past recordings|entire history)\b", question):
        scope = "all"
    elif re.search(r"\b(this (?:clip|recording)|latest (?:clip|recording))\b", question):
        scope = selected_id
    else:
        scope = (previous or {}).get("scope") or selected_id
    if scope == selected_id:
        return [pawmemory.load(connection, dog_id, selected_id)], scope
    rows = pawmemory.list_recordings(connection, dog_id, limit=101)
    results = []
    for row in rows[:100]:
        result = pawmemory.load(connection, dog_id, row["recording_id"])
        # An exact calendar day requires a verified recording clock.
        if scope == "all" or any(
            event["observed_at"] and datetime.fromisoformat(event["observed_at"]).astimezone(
                ZoneInfo(result["recording"]["timezone"])
            ).date().isoformat() == scope for event in result["events"]
        ):
            results.append(result)
    return results, scope


def answer(connection, dog_id, recording_id, question, previous=None, *, selected_result=None):
    text = question.casefold().strip()
    dog = pawmemory.get_dog(connection, dog_id)
    prefix = "Simulated demonstration. " if dog["profile_kind"] == "simulated" else ""
    activity = activity_in(text)
    followup = bool(re.match(r"(why|when|where|what about|and|how so)\b", text))
    if activity is None and followup:
        activity = (previous or {}).get("activity")
    if selected_result is None:
        results, scope = scope_for(connection, dog_id, text, recording_id,
                                   previous if followup else None)
    else:
        results, scope = [selected_result], recording_id
        if selected_result["comparison"].get("example_time"):
            prefix = "Compared with the fictional example routine. "
    response = {"answer": "", "citations": [], "activity": activity, "scope": scope, "intent": "unknown"}

    def finish(message, intent, cited=()):
        return {**response, "answer": prefix + message, "intent": intent,
                "citations": [cite(result, event) for result, event in cited][:8]}

    if re.search(r"\bhow long (?:is|was) (?:the|this) (?:video|recording|clip)\b", text) and len(results) == 1:
        length = pawjournal.offset(results[0]["coverage"]["duration_seconds"])
        return finish(f"The recording is {length} long. The report lists the frames reviewed.", "coverage")
    if re.search(LIMITED_FACTS, text):
        return finish(INSUFFICIENT, "insufficient_evidence")
    if re.search(r"\b(yesterday|last week|last month|today|this morning|this afternoon)\b", text) and scope == recording_id:
        # “Today” is common shorthand for the selected recording; other dates must be explicit.
        if not re.search(r"\btoday\b", text) or re.search(r"\b(yesterday|last week|last month|this morning|this afternoon)\b", text):
            return finish("Choose the recording or give an exact date in YYYY-MM-DD format.", "insufficient_evidence")
    if not results:
        return finish("No selected-dog observations have a verified recording time on that date.", "insufficient_evidence")
    relevant = [
        (result, event) for result in results for event in result["events"]
        if event["activity"] != "unknown" and activity_matches(event, activity)
        and (scope in {recording_id, "all"} or (event["observed_at"] and
             datetime.fromisoformat(event["observed_at"]).astimezone(
                 ZoneInfo(result["recording"]["timezone"])).date().isoformat() == scope))
    ]
    relevant_keys = {(result["recording"]["recording_id"], event["event_no"]) for result, event in relevant}
    findings = [(result, alert) for result in results for alert in result["alerts"]
                if any((result["recording"]["recording_id"], number) in relevant_keys
                       for number in alert["event_numbers"])]
    alert_keys = {(result["recording"]["recording_id"], number)
                  for result, alert in findings for number in alert["event_numbers"]}
    alert_evidence = [(result, event) for result, event in relevant
                      if (result["recording"]["recording_id"], event["event_no"]) in alert_keys]
    anomaly_intent = bool(re.search(r"\b(unusual|anomal\w*|rare|alert\w*|deviation\w*|normal)\b", text))
    previous_anomaly = followup and (previous or {}).get("intent") == "alerts"
    if re.search(r"\b(recommend\w*|tomorrow|suggest\w*)\b|what should (?:i|we)\b", text):
        actions = [alert["suggested_action"] for _, alert in findings]
        if not actions and activity is None:
            actions = [action for result in results[:3] for action in result["report"]["recommendations"]]
        if activity and not actions:
            return finish("The available evidence does not support a specific action for that activity.", "insufficient_evidence")
        tomorrow = results[0]["report"]["tomorrow"] if "tomorrow" in text else ""
        return finish(" ".join([*dict.fromkeys(actions), *([tomorrow] if tomorrow else [])]),
                      "recommendations", alert_evidence)
    if anomaly_intent or previous_anomaly:
        if not findings:
            return finish("No unusual event is supported for this selection. " + results[0]["comparison"]["reason"], "alerts")
        messages = []
        for result, alert in findings[:5]:
            message = f"{pawjournal.human(alert['activity']).capitalize()} at {pawjournal.offset(alert['first_sample_seconds'])}. {alert['why']}"
            if "why" in text or "explain" in text:
                message += f" One possible explanation is that {alert['hypothesis'][0].lower() + alert['hypothesis'][1:]} {alert['uncertainty']}"
            messages.append(message)
        return finish(" ".join(messages), "alerts", alert_evidence)
    if re.search(r"\b(history|historical|routine|baseline|typical|usually|compar\w*)\b", text):
        comparisons = [
            (result, decision) for result in results for decision in result["comparison"]["comparisons"]
            if (result["recording"]["recording_id"], decision["event_no"]) in relevant_keys
        ][:6]
        if not comparisons:
            return finish(results[0]["comparison"]["reason"], "comparison")
        return finish(" ".join(f"{pawjournal.human(item['activity']).capitalize()}. {item['reason']}"
                               for _, item in comparisons), "comparison",
                      [(result, event) for result, event in relevant if any(
                          owner is result and event["event_no"] == item["event_no"] for owner, item in comparisons
                      )])
    if re.match(r"why\b", text):
        return finish("The visual record can describe what happened, but it cannot establish the cause.",
                      "insufficient_evidence", relevant)
    if re.search(r"\b(interact\w*|objects?|touch\w*)\b", text) and relevant:
        interactions = []
        for result, event in relevant:
            detail = event["interaction"].strip().rstrip(".")
            if detail.casefold() in {"", "none", "no", "unknown"}:
                continue
            objects = [pawjournal.human(item) for item in event["objects"]]
            suffix = f" Objects in view: {', '.join(objects)}." if objects else ""
            interactions.append(f"{pawjournal.offset(event['start_seconds'])} · {detail}.{suffix}")
        if interactions:
            return finish(" ".join(dict.fromkeys(interactions[:8])), "observations", relevant)
        return finish("The available samples do not establish a clear object interaction.", "insufficient_evidence")
    if activity or re.search(r"\b(what|when|where|summar\w*|observ\w*|happen\w*|across)\b", text):
        if not relevant:
            return finish("The available samples do not show clear evidence for that activity.", "insufficient_evidence")
        descriptions = [
            f"{pawjournal.offset(event['start_seconds'])}"
            + (f" in {result['recording']['source_video']}" if len(results) > 1 else "")
            + f" · {event['description']} ({event['strength']} evidence)."
            for result, event in relevant[:8]
        ]
        if len(relevant) > 8:
            descriptions.append(f"Showing the first eight of {len(relevant)} matching samples.")
        if scope != recording_id:
            descriptions.append("Search covered the dog's 100 most recent imports at most.")
        if re.search(r"\bwhere\b", text):
            descriptions = [f"{pawjournal.offset(event['start_seconds'])} · {event['location'] or 'Area unclear'}."
                            for _, event in relevant[:8]]
        if "today" in text:
            descriptions.insert(0, "For the selected recording:")
        return finish(" ".join(descriptions), "observations", relevant)
    return finish("Ask what happened, when an activity appeared, whether it was unusual, or what to check next.",
                  "insufficient_evidence")
