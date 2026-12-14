"""The keep call: one conversation record in; an errand for later, a note about a place, or None out. Chatter is None: a reminder for every line made the list junk."""
from agent.model import ModelCancelled

SYSTEM = "You keep a short list of reminders and notes for yourself while playing a video game. Reply with one JSON object."
KINDS = ("arrive", "see", "meter_low")  # the same kinds as player/intents.py
WRITE_KINDS = ("errand for later", "do it now", "chatter or greeting", "advert", "tip or advice", "information about this spot", "note about a place")
FRAME = ("Think like a person playing this game for the first time, with a sticky note in hand. Most of what a game says is chatter, greetings, jokes, adverts, tips and remarks: "
         "you would not write those down as errands. You write an errand only when someone asks you to go somewhere or do something there later, so you will not forget it. "
         "Expect an errand in only about 1 in 15 texts. A text that tells you what a place has (a shop, a healer, a person) is a note about that place.")
EXAMPLES = """Examples from a different game:
  BAKER said (when you faced them and pressed A): "Lovely weather today!" -> chatter or greeting
  A text came up (when you faced a thing and pressed A): "No swimming! Danger!" -> information about this spot
  A text came up (by itself, without you doing anything): "Buy SUPER CLEAN soap! Now in every store!" -> advert
  GUARD said (when you faced them and pressed A): "You can't pass here without a permit." -> information about this spot
  TRADER said (when you faced them and pressed A): "My cousin runs the BOAT SHOP in PORT GREY, go and see it some time!" -> note about a place: PORT GREY, "has the BOAT SHOP"
  SMITH said (when you faced them and pressed A): "My daughter in HILLFORD needs this letter. Could you take it to her?" -> errand for later: arrive HILLFORD, "give the letter to the smith's daughter", until see DAUGHTER
  GRANDMA said (by itself, without you doing anything): "The DOCTOR wants to see you at the clinic." -> errand for later: see DOCTOR, "go and talk to the doctor", until none"""
ASK = ("First write your thought (who is talking, what they want, is it chatter or an errand). Then kind, one of: " + ", ".join(WRITE_KINDS) + ". "
       "For an errand: when (arrive: when you get to a place; see: when a person or thing is in sight; meter_low: when your health is low), "
       "on (the place, person or thing), then (what you will do, in your own words), until (arrive / see / meter_ok, and its place, person or thing: what shows it is carried out). "
       "For a note about a place: on (the place), then (what it has, in a few words).")
SCHEMA = {"type": "object", "required": ["thought", "kind", "when", "on", "then", "until_when", "until_on"], "properties": {
    "thought": {"type": "string"}, "kind": {"enum": list(WRITE_KINDS)}, "when": {"enum": [*KINDS, "none"]}, "on": {"type": "string"}, "then": {"type": "string"},
    "until_when": {"enum": ["arrive", "see", "meter_ok", "none"]}, "until_on": {"type": "string"}}}


def _how(rec):
    if rec.get("opened_by") != "facing": return "by itself, without you doing anything"
    return "when you faced them and pressed A" if rec.get("speaker") or rec.get("faced") == "person" else "when you faced a thing and pressed A"  # a named speaker is a person, whatever the faced cell looked like


def ask_keep(model, rec: dict, here: str) -> dict | None:
    """The reply for one conversation record, or None. One reply at temperature 0: on whole records with this framing the vote added nothing."""
    text, speaker = rec["text"], rec.get("speaker") or ""
    source = f"{speaker} said" if speaker else "A text came up"
    user = "\n\n".join([FRAME, EXAMPLES, f"You are in: {here or 'unknown'}.", f'{source} ({_how(rec)}): "{text}"', ASK])
    try:
        d = model.ask(SYSTEM, user, [], SCHEMA, role="keep", temperature=0.0).data
    except ModelCancelled:
        raise
    except Exception:
        return None
    if not isinstance(d, dict): return None
    on, then = str(d.get("on") or "").strip(), str(d.get("then") or "").strip()
    if not on or not then: return None
    if d.get("kind") == "note about a place": return {"kind": "note", "on": on, "then": then, "line": text}
    if d.get("kind") != "errand for later" or d.get("when") not in KINDS: return None
    until_when, until_on = d.get("until_when"), str(d.get("until_on") or "").strip()
    until = None if until_when in (None, "none") or (until_when != "meter_ok" and not until_on) else {"when": until_when, "on": until_on}
    return {"kind": "errand", "when": d["when"], "on": on, "then": then, "until": until, "line": text}
