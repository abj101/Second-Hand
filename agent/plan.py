"""Build planner prompts and return their proposed notebook operations."""

import copy
from dataclasses import dataclass

SYSTEM = (
    "You are the strategist in an unfamiliar game; quests are outcomes in the game world, never buttons, directions, or coordinates, and another model chooses the moves. "
    "Reply with operations that change your notebook, or with no operations when nothing should change; "
    "each operation is applied in order or answered with an error; you see the results next time. "
    "A quest's why cites the t-keys the quest comes from; if no game text supports it, give one sentence. "
    "Target the place, exit, thing, frontier, or unexplored outcome being pursued; use unexplored only for new places or ground, and a frontier for an unseen edge of a known place supported by nearby text or things; target that frontier to keep a heading within known ground; mostly walled approaches likely mark the world edge, and a closed frontier reports continuing frontiers; when a quest's target is reached you are asked whether the quest is achieved: answer done with why, or give it a new target "
    "Game text that asks you to go somewhere, find, get, give or do something is an objective: add it with op objective citing its t-keys; quests are steps toward an objective (field for); close an objective with done only when shown memory or text shows it happened. "
    "Close a quest with done or drop and a reason; the first open quest is worked on now, and top changes it; "
    "when game text names something or somewhere you can see on the map, you may name it with op name, citing the text; such a name stays a guess (shown 'maybe') until the game itself names it when you talk to it. Heard here lists speakers no thing here carries yet; when the map shows which character spoke, name it (op name, key its letter, citing the t-key). Use name key here for a cited spot name; record what you expect, because wrong guesses are evidence; return only JSON."
    " When you retarget a quest, give its new text too if the old text names another place or thing. "
    "A thing's said: keys are the game text it showed when you talked to it."
)
REPLY = (
    'Reply JSON: {"ops":[{"op":"add|objective|done|drop|reopen|top|target|name","key":"id",'
    '"text":"text","why":"t-keys or one sentence when no game text supports the quest","target":"place-id, thing-id, frontier id or unexplored",'
    '"reason":"reason","expect":"expected find, up to 40 characters","for":"objective key"}],"why":"why this plan"}. '
    "Use only fields needed by each operation; include at most 8 operations. Top, target, done and drop take an open quest key (add creates one); done and drop need a reason sentence; name's key is a map letter or label; target may carry text, the quest's new wording. "
    "Use names and targets only when their IDs appear in Map and memory; never infer IDs from labels or coordinates. A name op must cite a shown t-key; use other ops only when their keys and targets are supported by shown memory, and do not add unrelated ops."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "ops": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "objective", "done", "drop", "reopen", "top", "target", "name"]},
                    "key": {"type": "string", "maxLength": 40},
                    "text": {"type": "string"},
                    "for": {"type": "string", "maxLength": 8},
                    "why": {"oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ]},
                    "target": {"type": "string"},
                    "expect": {"type": "string", "maxLength": 40},
                    "reason": {"type": "string"},
                },
            },
        },
        "why": {"type": "string", "maxLength": 200},
    },
    "required": ["ops", "why"],
}

QUEST_STEPS = "A quest may carry steps: an ordered list of short outcomes, each with a done_when you could see on screen; give steps when a quest needs more than one outcome, and rewrite the remaining ones with op steps when a step fails."


@dataclass
class Plan:
    ops: list | None
    why: str


def plan(model, trigger: str, notebook, view: str, screen_text: list, recent: list[str], evidence: str | None = None, lessons: str = "", quest_steps: bool = False) -> Plan:
    parts = [f"Trigger: {trigger}", notebook.render(), f"Evidence since last plan: {evidence or 'none'}", f"Map and memory: {view or 'none'}"]
    if lessons: parts.append(f"Lessons (your own earlier play; may be wrong; screen wins): {lessons}")
    system, reply, schema = SYSTEM, REPLY, SCHEMA
    if quest_steps:
        system += " " + QUEST_STEPS
        reply = reply.replace('"op":"add|objective|done|drop|reopen|top|target|name"', '"op":"add|objective|done|drop|reopen|top|target|name|steps"')
        reply = reply.replace('"for":"objective key"}', '"for":"objective key","steps":[{"goal":"...","done_when":"..."}]}')
        reply += "; steps (on add or op steps) is the ordered remaining outcomes"
        schema = copy.deepcopy(SCHEMA)
        item = schema["properties"]["ops"]["items"]
        item["properties"]["op"]["enum"].append("steps")
        item["properties"]["steps"] = {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "object", "properties": {
            "goal": {"type": "string"}, "done_when": {"type": "string", "maxLength": 80}}, "required": ["goal", "done_when"], "additionalProperties": False}}
    parts.extend((f"Text on screen now: {'; '.join(str(text) for text in screen_text) or 'none'}",
                  f"Recent actions: {'; '.join(recent) or 'none'}", reply))
    prompt = "\n".join(parts)
    data = model.ask(system, prompt, [], schema, role="plan").data
    data = data if isinstance(data, dict) else {}
    ops = data.get("ops")
    why = data.get("why")
    return Plan(ops if isinstance(ops, list) else None, why[:200] if isinstance(why, str) else "")
