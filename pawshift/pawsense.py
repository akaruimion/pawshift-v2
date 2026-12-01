"""Local Qwen temporal inference and evidence validation."""

import json
import re
from threading import Lock
from time import perf_counter
from typing import Literal

from ollama import Client, ResponseError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pawgen import MODEL

ADAPTATION = "pawsense-v2.0"
LOCAL_HOST = "http://127.0.0.1:11434"
INFERENCE_LOCK = Lock()

Activity = Literal[
    "resting", "settling", "walking", "running", "jumping", "playing",
    "bowl_interaction", "eating", "drinking", "sniffing", "exploring",
    "grooming", "self_scratching", "surface_scratching", "window_attention",
    "entrance_attention", "pacing", "circling", "chewing", "digging",
    "stretching", "possible_elimination", "other", "unknown",
]
Region = Literal[
    "rest_area", "feeding_area", "window", "entrance", "furniture",
    "open_floor", "outdoors", "other", "unknown",
]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frame: int = Field(ge=1, le=4)
    cue: str = Field(min_length=1, max_length=140)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dog_visible: bool
    activity: Activity
    secondary: list[Activity] = Field(max_length=2)
    posture: Literal["lying", "sitting", "standing", "airborne", "mixed", "unknown"]
    region: Region
    location: str = Field(max_length=100)
    objects: list[str] = Field(max_length=5)
    interaction: str = Field(max_length=140)
    description: str = Field(min_length=1, max_length=180)
    evidence: list[Evidence] = Field(max_length=4)
    strength: Literal["strong", "moderate", "limited"]
    uncertainty: str = Field(max_length=160)


PROMPT = """You observe one dog for PawShift. This contact sheet shows consecutive
samples from one brief burst. Read top left, top right, lower left, lower right, by
the printed frame number. Blank panels are not frames. Return one concise JSON
observation about the clearest activity. Give concrete visible cues, such as
"muzzle touching ball", each citing the frame number where it appears. Leave
secondary empty unless a separate action has its own cited cue. A carpet or rug
is open_floor unless it is clearly the dog's bed. Prefer visible interactions over
posture. Compare positions, limbs and objects across panels to identify activity.
For walking or running look for changed limb positions and displacement. Use
jumping if visibly airborne above the support surface with a compatible change
in height or takeoff/landing pose. Use pacing only with visible repetition and
reversal, never for simple walking. For bowl use describe mouth/bowl contact and
say eating or drinking only when the contents or consumption are distinguishable.
For toy play name the object only if identifiable. Resting means a supported
still posture, with no inference of sleep. Keep location and interaction concrete.
Use limited evidence for ambiguous cues, obstructed views or unclear identity
when several dogs are visible. Use unknown if the dog or action cannot be
identified. Use strong only for clear cues in at least two different panels.
Avoid claims about events between panels, continuous duration, sounds, intent,
emotion, medical state or who the dog is. Give uncertainty even if minimal.
Use short phrases for objects and cues. Describe the primary activity in a single
sentence with no speculation. Give a concrete uncertainty such as an obscured
mouth or motion between samples. An empty uncertainty is allowed if none is apparent."""


def analyze(window, request=None):
    if window.image is None:
        return {"status": "failed", "attempts": [], "error": "No frames decoded in this window."}
    if request is None:
        # A cold Ollama request can spend over a minute loading the vision model.
        request = Client(host=LOCAL_HOST, timeout=150).chat
    attempts = []
    correction = ""
    for attempt in range(2):
        started = perf_counter()
        tokens = None
        try:
            with INFERENCE_LOCK:
                response = request(
                    model=MODEL,
                    messages=[{"role": "user",
                               "content": PROMPT + f" Only frames 1 through {len(window.timestamps)} exist." + correction,
                               "images": [window.image]}],
                    format=Observation.model_json_schema(), think=False,
                    options={"temperature": 0, "num_ctx": 4096, "num_predict": 600},
                    keep_alive="15m",
                )
            tokens = response.eval_count
            observation = Observation.model_validate_json(response.message.content)
            frames = {item.frame for item in observation.evidence}
            if any(index > len(window.timestamps) for index in frames):
                raise ValueError("Response cited a frame absent from the sheet.")
            if observation.dog_visible and not frames:
                raise ValueError("A visible observation requires at least one frame citation.")
            if observation.dog_visible and not all(item.cue.strip() for item in observation.evidence):
                raise ValueError("Evidence cues must contain visible detail.")
            if not observation.dog_visible:
                observation = Observation(
                    dog_visible=False, activity="unknown", secondary=[], posture="unknown",
                    region="unknown", location="", objects=[], interaction="",
                    description="A dog could not be identified in the sampled frames.",
                    evidence=[], strength="limited", uncertainty="The dog may be outside the sampled view.",
                )
            elif len(frames) < 2:
                observation.strength = "limited"
            attempts.append({"seconds": round(perf_counter() - started, 3),
                             "tokens": tokens, "status": "valid"})
            return {"status": "success", "attempts": attempts,
                    "observation": observation.model_dump()}
        except ValidationError as error:
            details = error.errors(include_input=False, include_url=False)
            message = json.dumps([{"field": item["loc"], "type": item["type"]} for item in details])
        except (ResponseError, ConnectionError, TimeoutError, ValueError) as error:
            message = str(error)[:250]
        except Exception as error:
            # The Ollama HTTP client can propagate transport-specific timeout types.
            message = f"{type(error).__name__}: {str(error)[:160]}"
        attempts.append({"seconds": round(perf_counter() - started, 3),
                         "tokens": tokens, "status": "error", "error": message})
        correction = "\nThe previous answer was invalid. Use the exact schema and only existing frames."
        if attempt == 0 and tokens is None and message.startswith(("Connection", "Connect", "ReadTimeout")):
            break
    return {"status": "failed", "attempts": attempts, "error": attempts[-1]["error"]}


def interpreted(observation):
    """Keep model output available and qualify internally unsupported activity labels."""
    result = dict(observation)
    evidence_text = " ".join(item["cue"].replace("_", " ") for item in result["evidence"]).lower()
    activity = result["activity"]
    if activity in {"eating", "drinking"}:
        visible_detail = (
            r"\b(kibble|food|treats?|swallow\w*|chew\w*)\b" if activity == "eating"
            else r"\b(water|liquid|lap\w*|ripples?)\b"
        )
        if not re.search(visible_detail, evidence_text):
            bowl = "bowl" in evidence_text
            result.update(activity="bowl_interaction" if bowl else "unknown",
                          description=("The sampled frames suggest muzzle interaction with the bowl."
                                       if bowl else "The primary activity was unclear from the cited cues."),
                          interaction="Muzzle near the bowl" if bowl else "",
                          uncertainty="The cited cues do not establish consumption or bowl contents.",
                          strength="moderate" if bowl and result["strength"] == "strong" else
                                   result["strength"] if bowl else "limited")
            if bowl:
                result.update(region="feeding_area", location="By the visible bowl")
    elif activity == "resting" and result["posture"] == "standing":
        is_still = bool(re.search(r"\b(stand\w*|stationary|still)\b", evidence_text))
        result.update(activity="standing_still" if is_still else "unknown",
                      description=("The dog stood in the sampled frames."
                                   if is_still else "The model's activity and posture labels disagree."),
                      uncertainty="The sampled posture does not establish resting or sleep.")
        if not is_still:
            result["strength"] = "limited"
    elif activity == "pacing" and not (
        re.search(r"\b(repeat\w*|again|back and forth)\b", evidence_text)
        and re.search(r"\b(revers\w*|turn\w*|back and forth|opposite)\b", evidence_text)
    ):
        result.update(activity="unknown", strength="limited",
                      description="The sampled frames do not establish a repeated movement pattern.",
                      uncertainty="No repeated direction reversal was cited.")
    if result["activity"] != activity:
        result["model_activity"] = activity
    result["secondary"] = [value for value in result["secondary"]
                           if value not in {activity, result["activity"], "unknown", "other"}]
    for key in ("description", "location", "interaction"):
        result[key] = result[key].replace("_", " ")
    return result
