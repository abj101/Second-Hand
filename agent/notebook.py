import difflib
import json
import re
import time
from pathlib import Path

MAX_OPEN, MAX_OPS, MAX_MOVES = 5, 8, 40


def _refs(value):
    return [value] if isinstance(value, str) else value if isinstance(value, list) else []


class Notebook:
    def __init__(self, root: Path, *, ref=None, canon=None, label=None, refs=None, ties=None, route=None, is_exit=None, leads_to=None, name=None, confirm_spots=None, place_first=None, ground_far=None, frontier_state=None, frontier_entered=None, quest_steps=False) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.file, self.history = root / "notebook.json", root / "notebook.history"
        self.ref, self.canon = ref or (lambda text: None), canon or (lambda value: value)
        self.label, self.refs = label or (lambda target: value.partition(":")[2] if (value := str(target).strip()).partition(":")[0] in ("place", "thing") and ":" in value else value), refs or (lambda: [])
        self.ties, self.route = ties or (lambda text: []), route or (lambda ref: None)
        self.is_exit = is_exit or (lambda ref: False)
        self.leads_to = leads_to or (lambda ref: [])
        self.name = name or (lambda ident, text, key, step: None)  # applies a name the planner read in game text
        self.confirm_spots = confirm_spots or (lambda text, step: None)
        self.place_first = place_first or (lambda place: None)
        self.ground_far = ground_far or (lambda place, since: False)
        self.frontier_state = frontier_state or (lambda ref: None)
        self.frontier_entered = frontier_entered or (lambda ref, prev, here, step: False)
        self.quest_steps = bool(quest_steps)
        try:
            loaded = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        if isinstance(loaded, dict) and isinstance(loaded.get("text"), list) and isinstance(loaded.get("quests"), list):
            self.data = {"text": loaded["text"], "quests": loaded["quests"], "objectives": loaded.get("objectives", []), "last": loaded.get("last", {}), "here": loaded.get("here"),
                         "moves": loaded.get("moves", []), "status": loaded.get("status", {}), "region": loaded.get("region")}
            if not isinstance(self.data["objectives"], list): self.data["objectives"] = []
            if not isinstance(self.data["last"], dict): self.data["last"] = {}
            if not isinstance(self.data["moves"], list): self.data["moves"] = []
            if not isinstance(self.data["status"], dict): self.data["status"] = {}
            if isinstance(loaded.get("names"), list): self.data["names"] = loaded["names"]
            self.log = loaded.get("log", [])
        else:
            self.data = {"text": [], "quests": [], "objectives": [], "last": {}, "here": None, "moves": [], "status": {}, "region": None}
            self.log = []
        if not isinstance(self.log, list): self.log = []

    @property
    def focus(self):
        quest = self.focused_quest()
        return quest["key"] if quest else None

    def focused_quest(self):
        return next((q for q in self.data["quests"] if q.get("status") == "open"), None)

    def status(self, meters, step):
        # stale readings stay visible after a screen changes; add expiry only if they mislead.
        if not isinstance(meters, list): return
        valid = []
        for meter in meters:
            if not isinstance(meter, dict) or not isinstance(meter.get("name"), str) or not meter["name"].strip(): continue
            name, value, maximum = meter["name"].strip(), meter.get("value"), meter.get("max")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (maximum is not None and (isinstance(maximum, bool) or not isinstance(maximum, (int, float)))): continue
            unit = meter.get("unit") if meter.get("unit") == "%" else None
            valid.append((name, value, maximum, unit))
        if not valid: return
        latest = self.data.setdefault("status", {})
        for name, value, maximum, unit in valid:
            for old in [key for key in latest if key.casefold() == name.casefold()]: latest.pop(old)
            latest[name] = {"value": value, "max": maximum, "step": step, **({"unit": unit} if unit else {})}
        self._save([{"step": step, "op": "status", "value": latest}])

    def _known_key(self, key):
        return any(row.get("key") == key for row in self.data["text"] if isinstance(row, dict))

    def _expect_ok(self, value):
        return value is None or isinstance(value, str) and len(value.strip()) <= 40

    def _verdict(self, quest):
        expect = quest.get("expect")
        if not expect: return
        words = re.findall(r"[a-z0-9]+", expect.casefold())
        content = [w for w in words if w not in {"the", "a", "of", "to", "city", "town", "route"}] or words
        opened, closed = quest.get("opened", 0), quest.get("closed", 0)
        heard = " ".join(str(row.get("text", "")) for row in self.data["text"] if opened <= row.get("step", -1) <= closed)
        expected = set(content)
        named = (row.get("name", "") for row in self.data.get("names", []) if (row.get("ref", "").startswith("place:") or row.get("kind") == "spot") and opened <= row.get("step", -1) <= closed)
        matched = bool(content) and (expected <= set(re.findall(r"[a-z0-9]+", heard.casefold())) or any(expected <= set(re.findall(r"[a-z0-9]+", name.casefold())) for name in named))
        verdict = "right" if matched else "wrong" if quest.get("reason") == "explored" or quest.get("status") == "dropped" else "open"
        quest["verdict"] = verdict
        if verdict == "wrong": quest.setdefault("wrong_guesses", []).append({"expect": expect, "target": quest.get("target"), "closed": closed})

    def _no_target(self, target, name=False):
        ties = self.ties(target)
        if ties:  # the candidates are refs the planner can name; the closest-label list would hide them
            return f'target "{target}" is ambiguous: ' + ", ".join(f"{ref} ({place})" for ref, place in ties) + "; use one of these refs"
        labels = list(dict.fromkeys(l for r in self.refs() if (l := self.label(r)) and self.ref(l)))
        closest = difflib.get_close_matches(str(target), labels, n=3, cutoff=0)
        tail = f"closest: {', '.join(closest)}" if closest else "no known places or things yet"
        return f'"{target}" names no known thing or place; {tail}' if name else f'target "{target}" matches no known place or thing; {tail}'

    def _at_here(self, resolved):
        return resolved.startswith("place:") and self.data.get("here") is not None and resolved == self.canon(self.data["here"])

    def _already_here(self, resolved):
        return f"you are already in {self.label(resolved)}; a place target closes when you arrive there, so give a target only if going there is the outcome"

    def _resolve(self, target):
        resolved = self.ref(target) if target is not None else None
        if not isinstance(resolved, str) or not resolved.startswith(("place:", "thing:")):
            return None
        resolved = self.canon(resolved)
        return resolved if isinstance(resolved, str) and resolved.startswith(("place:", "thing:")) else None

    @staticmethod
    def _open_objective_error(objectives):
        opened = [o["key"] for o in objectives if o.get("status") == "open"]
        return "for must name an open objective (" + ("open: " + ", ".join(opened) if opened else "none open") + ")"

    def _apply(self, op, key, step, op_data, event):
        quests = self.data["quests"]
        quest = next((q for q in quests if q.get("key") == key), None)
        objectives = self.data.setdefault("objectives", [])
        objective = next((o for o in objectives if o.get("key") == key), None)
        if op == "objective":
            if not re.fullmatch(r"o\d+", key): return "objective key must be oN"
            if objective or any(q.get("key") == key for q in quests): return "key is already used"
            text, why = op_data.get("text"), _refs(op_data.get("why"))
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 80: return "text must be 1 to 80 characters"
            if not why or any(not isinstance(r, str) or not self._known_key(r) for r in why): return "objective why must cite game-text keys"
            if sum(o.get("status") == "open" for o in objectives) >= 3: return "maximum open objectives reached"
            value = {"key": key, "text": text.strip(), "why": why, "status": "open", "opened": step, "closed": None, "reason": None}
            objectives.append(value); event["objective"] = value
            return None
        if op in ("done", "drop") and objective and objective.get("status") == "open":
            reason = op_data.get("reason")
            why = op_data.get("why")
            if not reason and isinstance(why, str) and why.strip(): reason = why
            if not isinstance(reason, str) or not reason.strip(): return "reason is empty (a sentence, not t-keys)" if isinstance(why, list) else "reason is empty"
            objective.update(status="done" if op == "done" else "dropped", closed=step, reason=reason)
            event["objective"] = objective
            return None
        if (op in ("done", "drop", "top", "target") or op == "steps" and self.quest_steps) and (not quest or quest.get("status") != "open"):
            return f"{key} is not a quest yet; add it first" if not quest else f"{key} is closed ({quest['status']} at step {quest.get('closed')}); reopen it first"
        if op == "add":
            if any(q.get("key") == key for q in quests): return "key is already used"
            if re.fullmatch(r"o\d+", key): return "quest keys cannot look like objective keys (oN); use op objective for an objective, or a qN key for a quest"
            text, why = op_data.get("text"), op_data.get("why")
            if not isinstance(text, str) or not text.strip(): return "text is empty"
            expect = op_data.get("expect")
            if not self._expect_ok(expect): return "expect exceeds 40 characters"
            refs = [r for r in _refs(why) if isinstance(r, str) and self._known_key(r)]
            own = not refs
            if sum(q.get("status") == "open" for q in quests) >= MAX_OPEN: return "maximum open quests reached"
            objective_key = op_data.get("for")
            if objective_key is not None and not any(o.get("key") == objective_key and o.get("status") == "open" for o in objectives): return self._open_objective_error(objectives)
            target = op_data.get("target")
            resolved = "unexplored" if target == "unexplored" else self._resolve(target) if target is not None else None  # an add whose target names nothing known keeps its text and why: the quest just has no target
            if target is not None and resolved is None and self.ties(target): return self._no_target(target)
            if resolved and self._at_here(resolved): return self._already_here(resolved)
            value = {"key": key, "text": text, "why": [] if own else refs, "target": resolved,
                     "status": "open", "opened": step, "closed": None, "reason": None}
            if objective_key is not None: value["for"] = objective_key
            if isinstance(why, str) and (lessons := re.findall(r"\bl\d+\b", why)): value["lessons"] = lessons
            if isinstance(expect, str) and expect.strip(): value["expect"] = expect.strip()
            if own: value.update(basis=(why.strip() if isinstance(why, str) and why.strip() else text.strip())[:200], source="own")  # own ideas are trusted without reconciliation; add map-evidence reconciliation if needed
            if self.quest_steps and "steps" in op_data:
                steps = self._valid_steps(op_data["steps"])
                if steps is None: return "steps must be a list of 1 to 6 steps with a non-empty goal and done_when up to 80 characters"
                value.update(steps=steps, cursor=0)
            quests.append(value)
            event["quest"] = value
        elif op in ("done", "drop"):
            reason = op_data.get("reason")
            why = op_data.get("why")
            if not reason and isinstance(why, str) and why.strip(): reason = why
            if not isinstance(reason, str) or not reason.strip(): return "reason is empty (a sentence, not t-keys)" if isinstance(why, list) else "reason is empty"
            quest.update(status="done" if op == "done" else "dropped", closed=step, reason=reason)
            if reached := quest.get("reached"): quest["target"] = reached.get("target")
            self._verdict(quest)
            quest.pop("reached", None)
            event["quest"] = quest
        elif op == "reopen":
            reason = op_data.get("reason")
            if not quest or quest.get("status") not in ("done", "dropped"): return "key is not closed"
            if not isinstance(reason, str) or not reason.strip(): return "reason is empty"
            if sum(q.get("status") == "open" for q in quests) >= MAX_OPEN: return "maximum open quests reached"
            if quest.get("verdict") == "wrong" and not quest.get("wrong_guesses"):
                quest["wrong_guesses"] = [{"expect": quest.get("expect"), "target": quest.get("target"), "closed": quest.get("closed")}]
            quest.pop("verdict", None)
            quests.remove(quest)
            quests.insert(0, quest)
            quest.update(status="open", closed=None, by=None, reason=reason, reopened=step)
            event["quest"] = quest
        elif op == "top":
            quests.remove(quest)
            quests.insert(0, quest)
            event["quest"] = quest
        elif op == "target":
            target = op_data.get("target")
            if target is None: return "target is missing"
            expect = op_data.get("expect")
            if not self._expect_ok(expect): return "expect exceeds 40 characters"
            resolved = "unexplored" if target == "unexplored" else self._resolve(target)
            if resolved is None: return self._no_target(target)
            if resolved and self._at_here(resolved): return self._already_here(resolved)
            objective_key = op_data.get("for")
            if objective_key is not None and not any(o.get("key") == objective_key and o.get("status") == "open" for o in objectives): return self._open_objective_error(objectives)
            text = op_data.get("text")
            if "text" in op_data and (not isinstance(text, str) or not text.strip()): return "text is empty"
            quest.update(target=resolved, retargeted=step)
            if text is not None:
                quest.setdefault("texts", []).append(quest.get("text", ""))
                quest["text"] = text.strip()
                quest["text_step"] = step
            if objective_key is not None: quest["for"] = objective_key
            quest.pop("reached", None)
            if isinstance(expect, str):
                if expect.strip(): quest["expect"] = expect.strip()
                else: quest.pop("expect", None)
            event["quest"] = quest
        elif op == "steps" and self.quest_steps:
            proposed = self._valid_steps(op_data.get("steps"))
            if proposed is None: return "steps must be a list of 1 to 6 steps with a non-empty goal and done_when up to 80 characters"
            current = quest.get("steps", [])
            cursor = quest.get("cursor", 0)
            if not isinstance(current, list) or type(cursor) is not int or not 0 <= cursor <= len(current):
                return "quest steps are invalid"
            done = [dict(row, status="done") for row in current[:cursor] if isinstance(row, dict)]
            quest.update(steps=done + proposed, cursor=len(done))
            event["quest"] = quest
        elif op == "name":
            text, refs = op_data.get("text"), _refs(op_data.get("why"))
            resolved = "here" if key == "here" else self._resolve(key)
            if resolved is None or resolved != "here" and not resolved.startswith(("thing:", "place:")): return self._no_target(key, name=True)
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > 40: return "text must be 1 to 40 characters"
            if not refs or any(not isinstance(r, str) or not self._known_key(r) for r in refs): return "why must cite game-text keys"
            event["name"] = {"thing": resolved, "text": text.strip(), "why": refs}
            named = self.name(resolved, text.strip(), refs if resolved == "here" else refs[0], step)
            if resolved == "here" and not isinstance(named, dict): return "here is not a located world place"
            self.data.setdefault("names", []).append({"ref": resolved, "name": text.strip(), "kind": named.get("kind") if isinstance(named, dict) else None, "step": step, "why": refs})
            if resolved.startswith("place:") and self.data.get("here") and self.canon(self.data["here"]) != resolved:
                event["result"] = f"ok (named {self.label(resolved)}, not where you are)"
        if op in ("add", "objective", "done", "drop", "reopen", "top", "target", "name") or op == "steps" and self.quest_steps:
            return None
        return "unknown op"

    @staticmethod
    def _valid_steps(value):
        if not isinstance(value, list) or not 1 <= len(value) <= 6: return None
        result = []
        for row in value:
            if not isinstance(row, dict): return None
            goal, done_when = row.get("goal"), row.get("done_when")
            if not isinstance(goal, str) or not goal.strip() or not isinstance(done_when, str) or not done_when.strip() or len(done_when) > 80: return None
            status = row.get("status", "open")
            if status not in ("open", "done"): return None
            result.append({"goal": goal.strip(), "done_when": done_when, "status": status})
        return result

    def mark_step_done(self, key, step):
        quest = next((q for q in self.data["quests"] if q.get("key") == key and q.get("status") == "open"), None)
        if not self.quest_steps or not quest: return False
        steps, cursor = quest.get("steps"), quest.get("cursor")
        if not isinstance(steps, list) or type(cursor) is not int or not 0 <= cursor < len(steps) or not isinstance(steps[cursor], dict): return False
        steps[cursor]["status"] = "done"
        cursor += 1
        quest["cursor"] = cursor
        event = {"step": step, "op": "step_done", "key": key, "cursor": cursor}
        if cursor == len(steps):
            target = quest.get("target")
            quest.update(target=None, reached={"step": step, "reason": "all steps done", "target": target})
            event["reached"] = quest["reached"]
        self._save([event])
        return True

    def apply_ops(self, ops, step: int, why: str = "") -> list[dict]:
        rows, events = [], []
        if not isinstance(ops, list):
            rows.append({"op": None, "key": None, "result": "error: ops must be a list"})
        else:
            for index, raw in enumerate(ops, 1):
                op = raw.get("op") if isinstance(raw, dict) else None
                key = raw.get("key") if isinstance(raw, dict) else None
                event = {"step": step, "op": op, "key": key}
                error = None
                if index > MAX_OPS: error = "not applied: more than 8 ops"
                elif not isinstance(raw, dict): error = "op must be an object"
                elif op is None: error = "missing op"
                elif not isinstance(key, str) or not key.strip(): error = "missing key"
                elif len(key) > 40: error = "key exceeds 40 characters"
                else:
                    key = key.strip()
                    event["key"] = key
                    op_data = raw
                    error = self._apply(op, key, step, op_data, event)
                result = f"error: {error}" if error else event.get("result", "ok")
                row = {"op": op, "key": key if isinstance(key, str) else None, "result": result}
                rows.append(row)
                event["result"] = result
                events.append(event)
        self._close_crossed(step, events)  # a target set after its exit was used closes now, not at the next crossing
        self.data["last"] = {"step": step, "why": why, "results": rows}
        self._save(events + [{"step": step, "op": "last", "value": self.data["last"]}])
        return rows

    def heard(self, step: int, speaker: str | None, where: str, text: str, who=None, at=None, place=None) -> str:
        key = f"t{len(self.data['text']) + 1}"
        value = {"key": key, "step": step, "speaker": speaker, "where": where, "text": text,
                 "who": self.canon(who) if who else None}
        if place is not None: value["place"] = place
        if at is not None: value["at"] = at
        self.data["text"].append(value)
        self.confirm_spots(text, step)
        events = [{"step": step, "op": "text", "value": value}]
        self._save(events)
        return key

    def observe(self, step: int, place: str | None, region=None) -> list[str]:
        """Close place quests on arrival after the target was set; crossings are kept for _close_crossed."""
        here = self.canon(place) if place is not None else None
        region_row = region if isinstance(region, dict) else None
        region_id = region_row.get("id") if region_row else region
        prev_region, self.data["region"] = self.data.get("region"), region_id
        prev, self.data["here"] = self.data["here"], here
        closed = []
        events = []
        if prev is not None and here is not None and prev != here:
            self.data["moves"] = (self.data["moves"] + [[step, prev, here]])[-MAX_MOVES:]
            closed.extend(self._close_crossed(step, events))
        for quest in self.data["quests"]:
            target = quest.get("target")
            since = quest.get("retargeted") if quest.get("retargeted") is not None else quest.get("opened")
            if quest.get("status") != "open" or not target: continue
            if target == "unexplored":
                first = self.place_first(here) if here else None
                new_place = type(since) is int and prev != here and type(first) is int and first >= since
                new_region = type(since) is int and region_row and region_id != prev_region and type(region_row.get("first")) is int and region_row["first"] >= since
                if new_region or new_place or type(since) is int and self.ground_far(here, since):
                    quest["reached"] = {"step": step, "reason": "reached" if new_region or new_place else "new ground", "target": target}
                    quest["target"] = None
                    closed.append(quest["key"]); events.append({"step": step, "op": "observe", "key": quest["key"], "quest": quest})
                # any newly minted place satisfies this target; add a directional frontier only if quests need precision.
                continue
            actor = self.frontier_state(target) if target.startswith("thing:") else None
            if (quest is self.focused_quest() and actor and actor.get("status") == "gone"
                    and str(actor.get("note", "")).startswith("left: step ")):
                last_seen = actor.get("last", step)
                reason = f"it is not here any more (last seen step {last_seen})"
                quest["reached"] = {"step": step, "reason": reason, "target": target}
                quest["target"] = None
                closed.append(quest["key"]); events.append({"step": step, "op": "observe", "key": quest["key"], "quest": quest})
                continue
            if target.startswith("thing:") and actor and actor.get("kind") == "frontier" and actor.get("src") == "map":
                frontier = actor
                reason = "explored" if frontier.get("status") == "resolved" and frontier.get("resolved_step", step) >= since else "entered" if here and prev != here and self.frontier_entered(target, prev, here, step) else None
                if reason:
                    quest["reached"] = {"step": step, "reason": reason, "target": target}
                    quest["target"] = None
                    closed.append(quest["key"]); events.append({"step": step, "op": "observe", "key": quest["key"], "quest": quest})
                continue
            if target.partition(":")[0] != "place": continue
            if (type(since) is int and step < since) or prev == here or here != self.canon(target): continue
            quest["reached"] = {"step": step, "reason": "reached", "target": target}
            quest["target"] = None
            closed.append(quest["key"])
            events.append({"step": step, "op": "observe", "key": quest["key"], "quest": quest})
        if events or prev != here or prev_region != region_id: self._save(events)
        return closed

    def unanswered_reached(self, step: int, applied: list[dict], seen: set[str]) -> list[str]:
        """Close a reached quest after two planner calls leave that quest unanswered."""
        answered = {row.get("key") for row in applied if row.get("result") == "ok" and row.get("op") in ("done", "drop", "target")}
        closed, events = [], []
        changed = False
        for quest in self.data["quests"]:
            reached = quest.get("reached")
            key = quest.get("key")
            if quest.get("status") != "open" or not reached or key not in seen: continue
            if key in answered:
                changed |= reached.pop("unanswered", None) is not None
                continue
            reached["unanswered"] = reached.get("unanswered", 0) + 1
            changed = True
            if reached["unanswered"] >= 2:
                reason = f"(not answered) {reached.get('reason', '')}".strip()
                quest.update(status="done", closed=step, reason=reason, by="fallback", target=reached.get("target"))
                self._verdict(quest)
                quest.pop("reached", None)
                closed.append(key)
                events.append({"step": step, "op": "done", "key": key, "reason": reason, "by": "fallback"})
        if changed: self._save(events)
        return closed

    def _close_crossed(self, step: int, events: list) -> list[str]:
        """Close a thing-target quest when an exit is crossed or a linked place is entered."""
        closed = []
        for quest in self.data["quests"]:
            target, opened = quest.get("target"), quest.get("opened")
            if quest.get("status") != "open" or not target or target.partition(":")[0] != "thing" or type(opened) is not int: continue
            route = self.route(target)
            crossed = route is not None and any(s >= opened - 1 and (a, b) == route for s, a, b in self.data["moves"])
            reason = "crossed" if crossed else "entered" if any(
                s >= opened - 1 and b in self.leads_to(target) for s, _, b in self.data["moves"]
            ) else None
            if reason is None: continue
            quest["reached"] = {"step": step, "reason": reason, "target": target}
            quest["target"] = None
            closed.append(quest["key"])
            events.append({"step": step, "op": "observe", "key": quest["key"], "quest": quest})
        return closed

    def note(self, step: int, text: str) -> None:
        text = str(text)
        if text:
            self.log.append({"step": step, "text": text})
            self._save([{"step": step, "op": "log", "text": text}])

    def _save(self, lines):
        if lines:
            with self.history.open("a", encoding="utf-8") as f:
                f.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
        self.log = self.log[-200:]
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps({**self.data, "log": self.log}, ensure_ascii=False, indent=1), encoding="utf-8")
        for wait in (0, .05, .1, .2, .4, .8):
            time.sleep(wait)
            try:
                tmp.replace(self.file)
                break
            except PermissionError:
                if wait == .8: raise

    def _game_text_for(self, quests):
        pending = [ref for q in quests for ref in _refs(q.get("why"))]
        seen, lines = set(), []
        for key in pending:
            if key in seen: continue
            seen.add(key)
            text = next((row for row in self.data["text"] if row.get("key") == key), None)
            if text:
                lines.append(text)
        return lines

    def _evidence(self, q):
        reached = q.get("reached")
        target = q.get("target") or (reached or {}).get("target")
        if reached:
            if target == "unexplored": return "reached new ground, still in the same place" if reached.get("reason") == "new ground" else "reached a place you have not been before"
            if target and target.startswith("thing:") and (frontier := self.frontier_state(target)) and frontier.get("kind") == "frontier" and frontier.get("src") == "map":
                if reached.get("reason") == "entered": return f"entered {self.label(target)}"
                labels = [self.label(f"thing:{row['id']}") for ident in frontier.get("continues", []) if (row := self.frontier_state(f"thing:{ident}"))]
                return f"{self.label(target)} explored" + (f"; map continues at {', '.join(labels)}" if labels else "")
            return f"{self.label(target)} target reached: {reached.get('reason')}"
        if q.get("by") != "observe" or not target:
            return q.get("reason", "")
        if target == "unexplored": return "reached a place you have not been before" if q.get("reason") != "new ground" else "reached new ground, still in the same place"
        if target.startswith("thing:") and (frontier := self.frontier_state(target)) and frontier.get("kind") == "frontier" and frontier.get("src") == "map":
            if q.get("reason") == "entered": return f"entered {self.label(target)}"
            next_rows = [self.frontier_state(f"thing:{ident}") for ident in frontier.get("continues", [])]
            labels = [self.label(f"thing:{row['id']}") for row in next_rows if row]
            return f"{self.label(target)} explored" + (f"; map continues at {', '.join(labels)}" if labels else "")
        if target.startswith("place:"): return f"reached {self.label(target)}"
        if q.get("reason") == "crossed" and self.is_exit(target): return f"went through {self.label(target)}"
        if q.get("reason") == "entered":
            place = next((b for _, _, b in reversed(self.data["moves"]) if b in self.leads_to(target)), None)
            if place: return f"entered {self.label(target)} ({self.label(place)})"
        said = [self._text_line(row, 160) for row in self.data["text"]
                if row.get("who") == self.canon(target) and row.get("step", 0) >= q.get("retargeted", q.get("opened", 0))][:2]
        return f"talked to {self.label(target)}, " + ("who said " + "; ".join(said) if said else "who said nothing yet")

    def _text_line(self, row, limit=None):
        at = row.get("at"); where = f"at {row.get('where', '?')}" + (f" ({at[0]},{at[1]})" if at is not None else "")
        if row.get("place") is not None: where = f"at {self.label('place:' + str(row['place']))}" + (f" ({at[0]},{at[1]})" if at is not None else "")
        value = f"{row['key']} {row.get('speaker') or 'text'} {where}: \"{row.get('text', '')}\""
        return value if limit is None else value[:limit]

    def render(self) -> str:
        d = self.data
        open_quests = [q for q in d["quests"] if q.get("status") == "open"]
        closed_all = sorted((q for q in d["quests"] if q.get("status") in ("done", "dropped")), key=lambda q: q.get("closed", 0), reverse=True)
        norm = lambda text: " ".join(re.findall(r"[a-z0-9]+", str(text).casefold()))
        groups = {}
        for q in closed_all: groups.setdefault((norm(q.get("text", "")), q.get("status"), q.get("target")), []).append(q)
        closed = sorted(groups.values(), key=lambda group: group[0].get("closed", 0), reverse=True)[:5]
        cited = self._game_text_for(open_quests)
        cited_keys = {row["key"] for row in cited}
        last = d["last"]
        lines = [f"Your last ops (step {last.get('step', 0)}):"]
        lines.extend(f"- {row.get('op')} {row.get('key')}: {row.get('result')}" for row in last.get("results", []))
        lines.extend(["Your last why:", str(last.get("why", ""))])
        open_objectives = [o for o in d.get("objectives", []) if o.get("status") == "open"]
        lines.append("Objectives (from game text):")
        for objective in open_objectives:
            cited_text = next((row for row in d["text"] if row.get("key") in _refs(objective.get("why"))), None)
            citation = f' ({cited_text["key"]}: "{cited_text.get("text", "")[:80]}")' if cited_text else ""
            lines.append(f"- {objective['key']}: {objective['text']}{citation}")
        lines.append("Open quests (first is worked on now):")
        status = sorted(reversed(list(d.get("status", {}).items())), key=lambda item: (item[1].get("max") is not None, item[1].get("step", 0)), reverse=True)[:4]
        if status: lines.append("Status (last seen): " + "; ".join(f"{name} {row['value']}{row.get('unit') or ('/' + str(row.get('max')) if row.get('max') is not None else '')} (step {row['step']})" for name, row in status))
        closed_by_text = {}
        for group in groups.values():
            for q in group: closed_by_text.setdefault(norm(q.get("text", "")), []).append(q)
        for q in open_quests:
            target = f" [target: {self.label(q['target'])}]" if q.get("target") else ""
            for_objective = f" [for {q['for']}]" if q.get("for") else ""
            reached = q.get("reached")
            reached_text = f" (target reached step {reached['step']}: {reached['reason']}; answer done or retarget)" if reached else ""
            lessons = f" (uses {', '.join(q['lessons'])})" if q.get("lessons") else ""
            lines.append(f"- {q['key']}: {q['text']}{for_objective}{target}{lessons}{reached_text}")
            if q.get("source") == "own": lines.append(f" (your own idea: {q.get('basis', '')})")
            if self.quest_steps and isinstance(q.get("steps"), list):
                cursor = q.get("cursor", 0)
                if type(cursor) is int:
                    lines.extend(f"  - {('done' if index < cursor or row.get('status') == 'done' else 'current' if index == cursor else 'next')}: {row['goal']} (done when: {row['done_when']})"
                                 for index, row in enumerate(q["steps"]) if isinstance(row, dict) and isinstance(row.get("goal"), str) and isinstance(row.get("done_when"), str))
            if prior := closed_by_text.get(norm(q.get("text", ""))):
                counts = ", ".join(f"{state} {sum(row.get('status') == state for row in prior)}\u00d7" for state in ("done", "dropped") if any(row.get("status") == state for row in prior))
                lines.append(f"  (closed before: {counts}; last: {prior[0].get('reason', '')})")
            lines.extend(f"  {self._text_line(row)}" for row in self._game_text_for([q]))
        closed_objectives = sorted((o for o in d.get("objectives", []) if o.get("status") in ("done", "dropped")), key=lambda o: o.get("closed", 0), reverse=True)[:5]
        lines.append("Recently closed:")
        lines.extend(f"- {o['key']} \"{o['text']}\": {o['status']} at step {o.get('closed')} \u2014 {o.get('reason', '')}" for o in closed_objectives)
        for group in closed:
            q = group[0]
            keys = [str(row.get("key", "")) for row in group]
            nums = sorted(int(key[1:]) for key in keys if re.fullmatch(r"q\d+", key))
            key_text = f"q{min(nums)}–q{max(nums)}" if len(nums) == len(keys) and nums == list(range(min(nums), max(nums) + 1)) else ",".join(keys)
            retarget = f" (target set by you at step {q['retargeted']})" if q.get("retargeted") is not None else ""
            expect = f"; expect {q['expect']}, verdict {q.get('verdict', 'open')}" if q.get("expect") else ""
            lessons = f" (uses {', '.join(q['lessons'])})" if q.get("lessons") else ""
            if len(group) > 1: lines.append(f"- {key_text} \"{q['text']}\": {q['status']} {len(group)}\u00d7 (last at step {q.get('closed')} \u2014 {self._evidence(q)}){retarget}{lessons}")
            else: lines.append(f"- {q['key']} \"{q['text']}\": {q.get('status')} at step {q.get('closed')} \u2014 {self._evidence(q)}{expect}{retarget}{lessons}")
        wrong = []
        for q in d["quests"]:
            guesses = q.get("wrong_guesses") or ([{"expect": q.get("expect"), "target": q.get("target"), "closed": q.get("closed")}] if q.get("verdict") == "wrong" and q.get("closed") is not None else [])
            wrong.extend({**guess, "key": q["key"], "text": q["text"]} for guess in guesses)
        wrong.sort(key=lambda guess: guess.get("closed") if isinstance(guess.get("closed"), int) else -1, reverse=True)
        wrong = wrong[:3]
        if wrong:
            lines.append("Wrong guesses (evidence):")
            lines.extend(f"- guessed {q['expect']} {self.label(q['target']) if q.get('target') else q['text']}: wrong, step {q.get('closed')}" for q in wrong)
        earlier, seen = [], set()
        for row in reversed(d["text"][:-8]):
            norm = " ".join(re.findall(r"[a-z0-9]+", str(row.get("text", "")).casefold()))
            if norm not in seen:
                seen.add(norm)
                earlier.append(row)
        recent = d["text"][-8:]
        uncited = [row for row in recent if row.get("key") not in cited_keys]
        whole, total = 0, 0
        for row in reversed(uncited):
            total += len(self._text_line(row))
            if total > 1000: break
            whole += 1
        cut = len(uncited) - whole
        recent_lines = [self._text_line(row) if i >= cut else self._text_line(row, 160) for i, row in enumerate(uncited)]
        game_lines = ["Game text:", *(self._text_line(row) for row in cited), *recent_lines]
        total_without_earlier = len("\n".join([*lines, *game_lines]))
        earlier_limit = min(900, 4500 - total_without_earlier - 1)
        if earlier and earlier_limit >= len("Earlier:"):
            block, used = ["Earlier:"], len("Earlier:")
            for row in earlier:
                remaining = earlier_limit - used - 1
                if remaining <= 0: break
                candidate = self._text_line(row, 160)
                marker = candidate.rfind(': "')
                if marker < 0: break
                first_word = re.search(r"[A-Za-z0-9]+", str(row.get("text", "")))
                minimum = marker + 3 + first_word.end() if first_word else marker + 3
                if len(candidate) < minimum: break
                if remaining < minimum: break
                line = candidate[:min(remaining, len(candidate))]
                block.append(line)
                used += 1 + len(line)
                if len(line) < len(candidate): break
            if len(block) > 1: lines.extend(block)
        # Earlier is capped at 900 characters and remaining notebook space; oldest unique texts fall out first.
        lines.extend(game_lines)
        return "\n".join(lines)

    def render_focus(self, label, recent=None) -> str:
        quest = self.focused_quest()
        lines = []
        status = sorted(reversed(list(self.data.get("status", {}).items())), key=lambda item: (item[1].get("max") is not None, item[1].get("step", 0)), reverse=True)[:4]
        if status: lines.append("Status (last seen): " + "; ".join(f"{name} {row['value']}{row.get('unit') or ('/' + str(row.get('max')) if row.get('max') is not None else '')} (step {row['step']})" for name, row in status))
        if quest:
            reached = quest.get("reached")
            target = quest.get("target") or (reached or {}).get("target")
            done_when = f" (target reached: {reached['reason']}; keep working toward the goal until the strategist decides)" if reached else ""
            if reached: pass
            elif target == "unexplored": done_when = " (done when: you reach a place you have not been before, or new ground far from where you have walked)"
            elif target:
                kind = target.partition(":")[0]
                if kind == "thing":
                    done_when = (f" (done when: you go through {label(target)})" if self.is_exit(target) else
                                 f" (done when: you enter {label(target)})" if self.leads_to(target) else
                                 f" (target: {label(target)}; close this quest with done when it is achieved)")
                else: done_when = f" (done when: you enter {label(target)})"
            objective = next((o for o in self.data.get("objectives", []) if o.get("key") == quest.get("for") and o.get("status") == "open"), None)
            if objective: lines.append(f"Objective: {objective['text']}")
            retargeted = quest.get("retargeted")
            text_step = quest.get("text_step", quest.get("opened", 0))
            if target and isinstance(retargeted, int) and retargeted > text_step:
                goal = f"Goal: reach {label(target)} (retargeted step {retargeted}; earlier wording: {quest['text']}){done_when}"
            else:
                goal = f"Goal: {quest['text']}{done_when}"
            lines.append(goal)
            if self.quest_steps and isinstance(quest.get("steps"), list):
                steps, cursor = quest["steps"], quest.get("cursor", 0)
                if type(cursor) is int and 0 <= cursor < len(steps) and isinstance(steps[cursor], dict):
                    current = steps[cursor]
                    lines.append(f"Now: step {cursor + 1}/{len(steps)}: {current.get('goal', '')} (done when: {current.get('done_when', '')})")
                    lines.extend(f"Then: {row['goal']} (done when: {row['done_when']})" for row in steps[cursor + 1:cursor + 3]
                                 if isinstance(row, dict) and isinstance(row.get("goal"), str) and isinstance(row.get("done_when"), str))
            lines.append("Because:")
            rows = self._game_text_for([quest])[:3]
            if quest.get("source") == "own": lines.append(f"(your own idea: {quest.get('basis', '')})")
        else:
            lines.extend(["Goal: (none)", "Because:"])
            rows = []
        text = lambda row, limit: f"{row.get('speaker') or 'text'}, step {row.get('step', '?')}: \"{row.get('text', '')}\""[:limit]
        newest = max(rows, key=lambda row: row.get("step", 0), default=None)
        cited = [text(row, None if row is newest else 160) for row in rows]  # newest whole while the focus block stays within 600 characters
        tail = ["Recent:"] + ([f"- {entry}"[:120] for entry in recent] if recent is not None else [f"- step {entry.get('step')}: {entry.get('text')}"[:120] for entry in self.log[-4:]])
        if len("\n".join(lines + cited + tail)) > 600: cited = [text(row, 160) for row in rows]
        return "\n".join(lines + cited + tail)
