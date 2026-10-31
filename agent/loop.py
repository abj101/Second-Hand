"""One game-neutral perception, choice, action, and learning cycle."""
import hashlib, json, os, re, time
from PIL import Image
from agent.act import act
from agent.brief import GENERAL, _load, load_brief
from agent.memory import VIEW_MATCH, _key
from agent.notebook import Notebook
from agent.observer import _blank, bar_fill, changed, cut, for_model, snap, wait_settled
from agent.perceive import perceive
from agent.plan import plan
from agent.predict import PRED, effects, result as action_result
from agent.skills import Ctx, SkillResult, press_seq, run_affordance, wait_until
from agent.tasks import STALL, Stuck
from agent.trace import Trace
from agent.space import DIRS, outward, push_dirs, route, walls_written
from agent.world import World, fail_key
CAPTION = 'The sprite inside the red box is the player\'s own character (you); list it with kind "player".'
def failure_cause(intent, label, stage, reason, tile=None, blocker=None):
    """The one factual cause of a failed act, read by planner and chooser: intent, failed stage, blocker when known, crossing tried or not."""
    text = f"{label} [{intent}] " + (f"failed at {stage}" if stage else f"failed: {reason}")
    if stage and reason not in ("route blocked", "exit not crossed", ""): text += f": {reason}"
    if tile: text += f"; blocked at ({tile[0]},{tile[1]})" + (f" by thing:{blocker}" if blocker else "")
    if stage == "route": text += "; no crossing attempted"
    elif stage == "crossing": text += "; crossing attempted"
    return text
def field_readings(fields, frame):
    """Field rows -> notebook status readings. Bars are measured from pixels; a printed a/b number is dropped when a bar
    with the same owner and label (case-insensitive) was measured and a/b disagrees with its fill by more than 0.05."""
    measured = [(" ".join(filter(None, (f.get("owner"), f.get("label")))), f, bar_fill(frame, f["box"]) if f["kind"] == "bar" else None) for f in fields]
    fills = {name.casefold(): fill for name, _, fill in measured if fill is not None}
    readings = []
    for name, field, fill in measured:
        if field["kind"] == "bar":
            if fill is not None: readings.append({"name": name, "value": round(100 * fill), "max": 100, "unit": "%"})
        elif field.get("value"):
            parts = field["value"].split("/")
            value, maximum = int(parts[0]), int(parts[1]) if len(parts) == 2 else None
            bar = fills.get(name.casefold())
            if bar is not None and maximum is not None and maximum > 0 and abs(value / maximum - bar) > 0.05: continue
            readings.append({"name": name, "value": value, "max": maximum})
    return readings
class Loop:
    def __init__(self, env, model, mem, game, looks=None, lessons=None):
        self.env, self.model, self.mem, self.game = env, model, mem, game
        if looks is not None:
            from agent.memory import Looks
            self.mem.looks = Looks(looks, run=self.mem.root.parent.name)
        if lessons is not None:
            from agent.lessons import Lessons
            self.lessons = Lessons(lessons)
        else: self.lessons = None
        self.flags = []
        self.quest_steps = False
        self.trace = Trace(mem.root.parent / "trace.jsonl"); self.step_no = 0
        self.place = None; self.prev = None; self.tile_px = getattr(env, "tile_px", None)
        self.move_frames = 16; self.stuck = Stuck()
        self.recent = self.trace.tail(5); self.cached = None; self.cached_hash = None; self.cached_marked = False; self.prev_frame = None; self.prev_frame_mark_eligible = None; self.prompt_version = "e5-perceiver-13"; self.cached_version = self.prompt_version
        self.seen_image, self.seen_marked = None, False
        self.cut_carry = False  # a cut seen while no world screen could be matched: the next world screen re-identifies the place
        self.pending_cut, self.pending_via, self.parse_failed, self.empty_streak, self.repair_used, self.repair_pending = False, None, False, 0, False, False
        self.pending_key = None  # intent key of the last action, for a cycle mark on the move it caused
        self.cause = None  # failure_cause text of the last failed act (planner and chooser read it)
        self.reperception_used = False  # read only by invalidate_live_observation (live view); remove with it
        self.world = World(mem, self.tile_px); self.world.tracker.wrap(env)
        self.observation_stamp = self.observation_age_ms = None; self.live_invalidation_reason = None
        self.events, self.t5_armed = [], False  # t5_armed: T5 fires once per no-quest period, armed by a new T1/T2/T3 (nothing heard yet: nothing a plan could cite)
        self.notebook = Notebook(mem.root, ref=self.world.ref, canon=self.world.canon, label=self.world.label, ties=self.world.ties, route=self.world.exit_route, is_exit=self.world.is_exit, leads_to=self.world.leads_to,
            name=lambda ref, text, key, step: self.world.name_here(text, key, step) if ref == "here" else self.mem.call(ref.partition(":")[2], text, step, tier="text", key=key, store="places" if ref.startswith("place:") else "entities"),
            confirm_spots=self.world.confirm_spots,
            refs=lambda: [f"place:{p['id']}" for p in mem.rows("places") if p.get("state") != "merged"] + [f"thing:{e['id']}" for e in mem.rows("entities") if e.get("state") != "merged"],
            place_first=lambda ref: (self.mem.get("places", str(ref).partition(":")[2]) or {}).get("first"), ground_far=self._ground_far,
            frontier_state=lambda ref: self.mem.get("entities", str(ref).partition(":")[2]),
            frontier_entered=lambda ref, prev, here, step: self.world.frontier_entered(ref, prev, here, step))
        self.text_replan = False
        self.last_plan, self._plan_row = None, None
        self.conversation, self.text_for_trigger = {"place": None, "lines": []}, ""
        self.fails, self.moves = {}, []
        self.new_places = []
        self._region_initialized = False
        self.planner_evidence, self.fail_baseline = [], {}
        self.pending = None  # read only by invalidate_live_observation (live view); remove with it
        self.unsettled = 0  # read only by invalidate_live_observation (live view); remove with it
        self.invocation = None  # the runner's manifest invocation number (set by scripts/run_agent.py)
        self.provenance_incomplete = False
        self._seq0 = None  # model.seq when the current outer step began: its model calls are (_seq0, seq]
    @property
    def pos(self): return self.world.pos
    @pos.setter
    def pos(self, value): self.world.pos = tuple(value)
    def invalidate_live_observation(self):
        """Discard pixel-dependent state after a live generation change or resume."""
        if not callable(getattr(self.env, "snapshot", None)): return
        had_pending = self.pending is not None
        self.cached = self.cached_hash = self.cached_version = None
        self.cached_marked = False; self.seen_image, self.seen_marked = None, False
        self.prev = self.prev_frame = None; self.prev_frame_mark_eligible = None
        last = self.mem.root.parent / "frames" / f"{self.step_no:06d}_after.png"  # what the agent last saw: the gap since then is checked like any step
        if last.exists(): self.prev_frame = Image.open(last).convert("RGB")
        else: self.cut_carry = True  # nothing to compare: re-identify at the next world screen
        self.pending = None; self.pending_cut = False; self.pending_via = self.pending_key = None
        self.repair_pending = False; self.parse_failed = False; self.empty_streak = self.repair_used = 0
        self.reperception_used = False; self.unsettled = 0; self.observation_stamp = self.observation_age_ms = None
        self.world.tracker.clear(); self.world._observed_per = self.world._prepared = None
        self.world.odometer.reset(); self.world._odo_px = (0, 0); self.world._prepared_segments = []
        self.world.tracker.phase = None; self.world.tracker.ignore = []
        self.world.drift = self.world.drift_ref = None
        for hud in self.world._hud.values(): hud["crop"] = None
        self.world.pa, self.world.actor_tiles, self.world._travelled = None, frozenset(), None
        self.live_invalidation_reason = "live_resume_cleared_pending" if had_pending else "live_resume_invalidated_pixels"
    def _observation_fields(self, stamp=None):
        stamp = stamp or self.observation_stamp
        if not stamp: return {}
        age = self.observation_age_ms if stamp is self.observation_stamp and self.observation_age_ms is not None else max(0, int((time.monotonic() - stamp["captured_monotonic"]) * 1000))
        return {"observation_generation": stamp["generation"], "observation_frame_seq": stamp["frame_seq"], "observation_age_ms": age}
    def _live_observation_stale(self, frame, stamp):
        current = self.env.snapshot()
        age = max(0, int((time.monotonic() - stamp["captured_monotonic"]) * 1000))
        self.observation_age_ms = age
        changed_scene = current.generation != stamp["generation"] or cut(frame, current.image, _blank(current.image) and not _blank(frame))  # a mostly-white menu is "blank" but unchanged
        return changed_scene, current, age
    def _see(self, frame, previous, *, force=False, screen_was_world=False):
        key = hashlib.sha256(frame.tobytes()).hexdigest()
        image, marked = self.world.mark(frame, screen_was_world)
        self.seen_image, self.seen_marked = image, marked
        if not force and key == self.cached_hash and marked == self.cached_marked and self.cached is not None and self.cached_version == self.prompt_version and not self.repair_pending: return self.cached, key, True, []
        ctx = GENERAL + "\n" + load_brief(self.game) + ("\nThe previous JSON was empty or malformed. Retry with compact JSON containing string screen and list text and entities; no prose. Use empty lists only for genuinely absent content and report visible details only." if self.repair_pending else "")
        if marked: ctx += "\n" + CAPTION
        per, reply = perceive(self.model, for_model(image), ctx); data = reply.data
        if data is None:
            try: json.loads(getattr(reply, "text", ""))
            except json.JSONDecodeError as parse_error: error = parse_error
            else: error = ValueError("expected a JSON object")
            per, reply = perceive(self.model, for_model(image), ctx + f"\nYour last reply was not valid JSON: {str(error)[:120]}. Reply again with compact valid JSON."); data = reply.data
        valid = isinstance(data, dict) and isinstance(data.get("screen"), str) and isinstance(data.get("text"), (list, str)) and isinstance(data.get("entities"), list)
        self.cached, self.cached_hash, self.cached_marked, self.cached_version = per, key, marked, self.prompt_version; self.repair_pending = False; self.parse_failed = not valid or not any((per["screen"], per["text"], per["entities"]))
        return per, key, False, []
    def step(self):
        start, calls, self._seq0 = time.perf_counter(), self.model.calls, getattr(self.model, "seq", None)
        self.world.odometer_begin(); self._marks = [("start", start)]
        before_set = wait_settled(self.env); before = before_set.frame; prior = self.place; self._mark("settle_before")
        self.observation_stamp = dict(before_set.frame_stamp) if before_set.frame_stamp else None
        self.observation_age_ms = None
        before_mark = bool(self.prev and self.prev.get("screen") == "world" and self.prev_frame is not None and not cut(self.prev_frame, before, before_set.blank_seen))
        if self.prev_frame is not None and hashlib.sha256(before.tobytes()).hexdigest() == hashlib.sha256(self.prev_frame.tobytes()).hexdigest() and self.prev_frame_mark_eligible is not None:
            before_mark = self.prev_frame_mark_eligible
        per, frame_hash, reused, _ = self._see(before, prior, screen_was_world=before_mark); marked = self.seen_marked; self._mark("perceive")
        if not reused:
            self.notebook.status(field_readings(per.get("fields", []), before), self.step_no + 1)
        player_fix = self.world.fix_player(per, before.size); self.empty_streak = self.empty_streak + 1 if self.parse_failed else 0; self.repair_used = self.repair_used if self.parse_failed else False
        modal = self.prev and {self.prev.get("screen"), per.get("screen")} <= {"world", "dialogue", "menu"} and self.prev.get("screen") != per.get("screen") and "world" in (self.prev.get("screen"), per.get("screen")) and not (self.pending_cut or self.cut_carry or before_set.blank_seen)
        before_seq = (before_set.frame_stamp or {}).get("frame_seq", self.world.odometer.seq)
        odo_cuts = self.world.odometer_start(before_seq, prior or self.world.current_place or self.mem.unplaced, self.step_no + 1, per)
        place = self.mem.match_place(per, self.step_no + 1, prev=prior, cut=(is_cut := bool((self.pending_cut or self.cut_carry or odo_cuts or prior and self.prev_frame is not None and cut(self.prev_frame, before, before_set.blank_seen)) and not modal)), via=self.pending_via, frame=before, tile_px=self.tile_px)
        unseen_crossing = None
        if prior and place != prior:
            crossings = {r["id"] for r in self.mem.rows("crossings")}
            self.world.unseen_cross(prior, place, self.step_no + 1)
            unseen_crossing = next((r["id"] for r in self.mem.rows("crossings") if r["id"] not in crossings), None)
            self._moved(prior, place, self.pending_via, self.step_no + 1, self.pending_key)
        self.place, self.pending_cut, self.pending_via, self.pending_key = place, False, None, None
        self.cut_carry = is_cut and per.get("screen") != "world"  # match_place keeps the place on a non-world screen: the cut waits for a world one
        self.world.unsettled = self.cut_carry
        size = before.size
        proj = self.world.before(per, place, prior, size, self.step_no + 1, frame=before)[0]
        self._retire_frontiers(self.step_no + 1)
        self._update_region(place, self.step_no + 1)
        self._observe_left_actor(place, self.step_no + 1)
        drift_fix = None
        self._learn(per.get("text", []), (self.prev or {}).get("text", []), self.step_no + 1, place, per.get("screen"))
        self.world.view_flags = self.flags
        self.world.focus_target = (self.notebook.focused_quest() or {}).get("target")
        self.world.view_texts = self.notebook.data["text"]
        view = self.world.view(self._goal_text(), place, self.fails); self._mark("world_before")
        self._plan_row = None
        if (trigger := self._plan_trigger(per)):
            events, self.events = self.events, []
            reached_before = {q.get("key"): tuple((q.get("reached") or {}).get(field) for field in ("step", "reason", "target")) for q in self.notebook.data["quests"]}
            reached_for_plan = {q.get("key") for q in self.notebook.data["quests"] if q.get("status") == "open" and q.get("reached")}
            evidence = self._evidence()
            recent = [f"{(r.get('choice') or {}).get('verb')} {(r.get('choice') or {}).get('target') or ''} -> {r.get('verdict')}" for r in self.recent]
            lesson_text = self.lessons.render() if self.lessons else ""
            p = plan(self.model, trigger, self.notebook, view, per.get("text", []), recent, evidence=evidence, lessons=lesson_text, quest_steps=self.quest_steps)
            self.new_places, self.planner_evidence = [], []
            results = self.notebook.apply_ops(p.ops, self.step_no + 1, p.why)
            self.notebook.unanswered_reached(self.step_no + 1, results, reached_for_plan)
            if p.ops and self.notebook.focus is None and any(not r["result"].startswith("ok") or r["op"] in ("done", "drop") for r in results):
                reached_for_plan = {q.get("key") for q in self.notebook.data["quests"] if q.get("status") == "open" and q.get("reached")}
                p = plan(self.model, "no open quest", self.notebook, self.world.view("", place, self.fails), per.get("text", []), recent, lessons=lesson_text, quest_steps=self.quest_steps)
                more = self.notebook.apply_ops(p.ops, self.step_no + 1, p.why); results += more
                self.notebook.unanswered_reached(self.step_no + 1, more, reached_for_plan)
                if p.ops and self.notebook.focus is None and all(r["result"].startswith("ok") for r in more):  # ok, but its quest was already accomplished
                    reached_for_plan = {q.get("key") for q in self.notebook.data["quests"] if q.get("status") == "open" and q.get("reached")}
                    p = plan(self.model, "no open quest", self.notebook, self.world.view("", place, self.fails), per.get("text", []), recent, lessons=lesson_text, quest_steps=self.quest_steps)
                    final = self.notebook.apply_ops(p.ops, self.step_no + 1, p.why)
                    results += final
                    self.notebook.unanswered_reached(self.step_no + 1, final, reached_for_plan)
            newly_reached = [q.get("key") for q in self.notebook.data["quests"] if q.get("reached") and reached_before.get(q.get("key")) != tuple(q["reached"].get(field) for field in ("step", "reason", "target"))]
            if newly_reached: self._closed(newly_reached, self.step_no + 1)
            changed = any(r["result"].startswith("ok") for r in results)
            if trigger.startswith("stuck:"): self.stuck.replanned(changed)
            self.last_plan = self.step_no + 1
            self.world.focus_target = (self.notebook.focused_quest() or {}).get("target")
            self.world.view_texts = self.notebook.data["text"]
            self.fail_baseline = {key: value.get("n", 0) for key, value in self.fails.items()}
            self._plan_row = {"trigger": trigger, "events": events, "focus": self.notebook.focus, "ops": results, "why": p.why}
            view = self.world.view(self._goal_text(), place, self.fails)
        self._mark("plan")
        affs, targets, intents = [], [], []  # intents: each affordance's intent key, resolved before input
        choice, player = None, next((e for e in per.get("entities", []) if e.get("kind", "").casefold() == "player"), None)
        act_route = travel_legs = None; refused = fallback = None  # route refusal reason; no route avoids the known blockers
        q = self.notebook.focused_quest()
        quest_targets = [quest["target"] for quest in self.notebook.data["quests"] if quest.get("status") == "open" and str(quest.get("target", "")).startswith("thing:") and (self.mem.get("entities", quest["target"].partition(":")[2]) or {}).get("kind") == "frontier"]
        if q and q.get("target") and q["target"] not in quest_targets: quest_targets.insert(0, q["target"])
        options = self.world.options(per, place, self.fails, self.step_no + 1, inputs=list(self.env.inputs()), targets=tuple(quest_targets)); self._mark("options")  # failure history is in the option notes
        recent = [f"step {r.get('step')}: {(r.get('choice') or {}).get('verb', '')} {(r.get('choice') or {}).get('target') or ''} -> {r.get('verdict')}" for r in self.recent[-4:]]
        place_row = self.mem.get("places", place) or {}; here = self.world.here(place)
        if place_row.get("name") and not place_row.get("called"): here += " (name guessed from the picture)"
        focus = f"{self.notebook.render_focus(self.world.label, recent=recent)}\nHere: {here}\nGame notes: {' '.join(_load(self.game).get('notes', []))}"
        step_available = bool(self.quest_steps and q and isinstance(q.get("steps"), list) and type(q.get("cursor", 0)) is int and 0 <= q.get("cursor", 0) < len(q["steps"]))
        a = act(self.model, per, focus, options, list(self.env.inputs()), "\n".join(_load(self.game).get("controls", [])), **({"step_done": True} if step_available else {})); self._mark("act")
        self._step_done(q, a, self.step_no + 1)
        if getattr(a, "replan", False):
            self.text_replan = True
            next((e for e in reversed(self.events) if e["kind"] == "T1"), {}).update(replan=True)
        picked = next((o for o in options if o["n"] == getattr(a, "option", None)), None)
        own_pick = picked if picked and picked.get("action") == a.action else None  # the option act picked, when its action is the one it answered with
        if per.get("screen") == "world" and not modal and self.tile_px: self.mem.remember_view(place, self.world.pos, before)
        action, i, onto, target_tile, target_place = a.action, None, False, None, None
        if action and "go_to" in action and action["go_to"].casefold().startswith("unexplored"):
            act_route = self._unexplored(place, action.get("dir"), action.get("frontier"))
            if act_route and player:
                explore_id = action.get("frontier") or f"{act_route['to'][0]},{act_route['to'][1]}"
                affs.append({"verb": "approach", "target": "unexplored", "at": player.get("at")}); targets.append(None)
                intents.append(self._fail_key(place, "approach", "unexplored", f"explore:{place}:{explore_id}")); i = len(affs) - 1
            else: act_route = action = None
        if action and "go_to" in action and act_route is None:
            resolved = self.world.resolve(action["go_to"], per, place); e = next((e for n, e in enumerate(per.get("entities", [])) if self.world.entity_ids.get(n) == resolved.get("id")), None) if resolved and resolved["kind"] == "screen" else None
            if resolved and (e or resolved["kind"] != "screen"):
                target_tile, target_place = resolved.get("tile"), resolved.get("place") or place
                ref = f"{'place' if resolved['kind'] == 'place' else 'thing'}:{resolved['id']}" if resolved.get("id") else None  # the name resolved to what it names
                affs.append({"verb": "approach", "target": (e or {}).get("name", action["go_to"]), "at": (e or {}).get("at")}); targets.append(resolved.get("id")); intents.append(self._fail_key(place, "approach", affs[-1]["target"], ref=ref)); i = len(affs) - 1
                if action.get("push"): intents[-1] += f">{action['push']}"
                onto = bool(action.get("onto")); t, act_route, blocked = self._approach_route(place, e, player, proj, intents[-1], push=action.get("push"), onto=onto)
                refused = "no route avoids blocker" if blocked else None
                travel_legs = self.world.plan(resolved, exit=own_pick.get("exit") if own_pick else None, push=action.get("push"), onto=action.get("onto", False)) if not e else None
                if travel_legs is None and not e: refused = "no known route"
            else: action = None
        if action and "buttons" in action:
            affs.append({"verb": "buttons", "target": " ".join(action["buttons"])}); targets.append(None); intents.append(self._fail_key(place, "buttons", affs[-1]["target"])); i = len(affs) - 1
        if action and "thing" in action:
            n, verb = action["thing"], action.get("verb")
            onto = bool(action.get("onto"))
            ident, entity = None, None
            if type(n) is int and 0 <= n < len(per.get("entities", [])):
                entity, ident = per["entities"][n], self.world.entity_ids.get(n)
            elif isinstance(n, str) and n.startswith("thing:"):
                ref = self.world.canon(n)
                if ref and ref.startswith("thing:"):
                    ident = ref.partition(":")[2]; row = self.mem.get("entities", ident)
                    if row and row.get("place") == place and row.get("status") != "gone":
                        anchor = snap(self.world.pa, self.world.size, self.tile_px) if row.get("tile") and self.world.pa and self.tile_px and self.world.size else None
                        at = [anchor[i] + (row["tile"][i] - self.world.pos[i]) * self.tile_px / self.world.size[i] for i in (0, 1)] if anchor else None
                        entity = {**row, "at": at}
            if entity and verb in ("approach", "interact", "select", "click"):
                target_tile = self.world._tile(ident) if ident else proj(entity.get("at")); target_place = (self.mem.get("entities", ident) or {}).get("place") or place
                aff = {"verb": verb, "target": entity.get("name", ""), "at": entity.get("at"), **({"path": action["path"]} if action.get("path") else {})}
                affs.append(aff); targets.append(ident); intents.append(self._fail_key(place, verb, aff["target"], ref=f"thing:{ident}" if ident else None)); i = 0
                if action.get("push"): intents[-1] += f">{action['push']}"
                if verb == "approach":
                    t, act_route, blocked = self._approach_route(place, entity, player, proj, intents[-1], push=action.get("push"), onto=action.get("onto", False))
                    refused = "no route avoids blocker" if blocked else None
                elif verb == "interact" and self.tile_px and player and not self.env.pointer:
                    t, act_route, blocked = self._approach_route(place, entity, player, proj, intents[-1], beside=True)
                    refused = "no route beside target" if blocked else None
            else: action = None
        if action and action.get("verb") in ("advance", "cancel", "type"):
            aff = {"verb": action["verb"], "target": "", "at": None}
            affs.append(aff); targets.append(None); intents.append(self._fail_key(place, action["verb"], "")); i = 0
        if action: choice = {"i": i, "why": a.why, "text": a.text}
        intent = ((own_pick or {}).get("intent_key") or intents[choice["i"]]) if choice else None  # captured before input: the same key execution, counters and trace use
        unknown = bool(choice and affs[choice["i"]].get("verb") in ("approach", "interact") and not self.env.pointer and
                       not any(e.get("kind", "").casefold() == "player" for e in per.get("entities", [])))
        if choice and self.observation_stamp:
            stale, current, age = self._live_observation_stale(before, self.observation_stamp)
            if stale:
                name = f"frames/{self.step_no + 1:06d}.png"; path = self.mem.root.parent / name
                path.parent.mkdir(parents=True, exist_ok=True); before.save(path)
                self.cached = self.cached_hash = None
                return self._hold_row(name, place, start, calls, observation_status="stale", execution="stale",
                    settle_frames={"before": before_set.waited, "after": None},
                    observation_generation=self.observation_stamp["generation"], observation_frame_seq=self.observation_stamp["frame_seq"],
                    observation_age_ms=age, stale_reason="scene_cut" if current.generation == self.observation_stamp["generation"] else "generation_changed")
        self._live(before, place, per, choice and {**affs[choice["i"]], "why": choice["why"], "text": choice["text"]}, a)
        if per.get("screen") == "world": self.world._record_view(per, before, reused, place, size, self.step_no + 1, self.world.pa, self.world.entity_ids)
        def actor_boxes():
            tracker = self.world.tracker
            if tracker.arr is None: return ()
            h, w = tracker.arr.shape[:2]; r = (self.tile_px or tracker.tile_px) / 2
            player = self.world.self_spot
            px, py = (player[0] * w, player[1] * h) if player else (None, None)
            return tuple((max(0, int(t["x"] - r)), max(0, int(t["y"] - r)),
                          min(w, int(t["x"] + r)), min(h, int(t["y"] + r)))
                         for t in tracker.tracks.values() if t["status"] == "live" and t["actor"] and
                         (px is None or max(abs(t["x"] - px), abs(t["y"] - py)) > r))
        skillctx = Ctx(self.env, self.model, self.tile_px, self.move_frames, actor_boxes=actor_boxes, self_spot=self.world.self_spot, odometer=self.world.odometer); pressed_from = tuple(self.world.pos)
        if choice and travel_legs is None and act_route is not None and affs[choice["i"]].get("verb") == "approach":
            t = target_tile
            if t is None:
                t = tuple(self.world.pos)
                for direction in act_route["dirs"]: t = (t[0] + DIRS[direction][0], t[1] + DIRS[direction][1])
            screen_target = next((e for e in per.get("entities", []) if e.get("name") == affs[choice["i"]].get("target")), {})
            push = act_route.get("push") if screen_target.get("kind", "").casefold() == "exit" or str(screen_target.get("name", "")).casefold().startswith("exit:") else None
            travel_legs = [{"place": place, "dirs": act_route["dirs"], "push": push, "expect": None, "cross": bool(push), "exit_tile": t, "target": {"kind": "screen", "tile": t}}]
        # one step per refusal; walk a relaxed route if one step proves too slow.
        if refused and choice:
            here = tuple(self.world.pos)
            row = self.mem.get("tiles", f"{place}@{here[0]},{here[1]}") or {}
            fallback_target = target_tile or proj(affs[choice["i"]].get("at"))
            if action and "go_to" in action and target_place and target_place != place:
                path = self.world._paths(place).get(target_place) or []
                if path and path[0][1].get("doors"): fallback_target = tuple(path[0][1]["doors"][0]["tile"])
            preferred = []
            if fallback_target:
                dx, dy = fallback_target[0] - here[0], fallback_target[1] - here[1]
                axes = [("RIGHT" if dx > 0 else "LEFT", abs(dx)), ("DOWN" if dy > 0 else "UP", abs(dy))]
                if abs(dy) > abs(dx): axes.reverse()
                preferred = [direction for direction, distance in axes if distance]
            fallback = next((direction for direction in dict.fromkeys([*preferred, *DIRS]) if direction not in row.get("blocked", [])), None)
        try:
            skill = press_seq(skillctx, [fallback]) if refused and fallback else SkillResult("blocked", refused, 0, 0, before, before, (0, 0), False, failure={"stage": "route", "reason": refused, "direction": None}) if refused else self.world.travel(skillctx, travel_legs, self.step_no + 1, self.trace) if travel_legs is not None and choice else wait_until(skillctx) if not affs or choice is None else press_seq(skillctx, affs[choice["i"]]["target"].split()) if affs[choice["i"]].get("verb") == "buttons" else run_affordance(skillctx, affs[choice["i"]], per, text=choice["text"], exit=False, **({"onto": True} if onto else {}), **({"route": act_route} if act_route else {}))
        except BaseException: self.pending_cut, self.pending_via, self.pending_key = cut(before, self.env.screenshot()), affs[choice["i"]].get("target") if choice else None, intent; self.cached = self.cached_hash = None; raise
        self._mark("skill")
        if choice and skill.status == "done" and self.conversation["lines"] and affs[choice["i"]].get("verb") == "select": self.conversation["lines"].append(f"(you chose {affs[choice['i']]['target']})")
        if choice and skill.status == "done" and affs[choice["i"]].get("verb") in ("approach", "interact") and choice["i"] < len(targets) and targets[choice["i"]]:
            self.world._promote([targets[choice["i"]]])
        self.tile_px = skillctx.tile_px; self.world.tile_px = self.world.odometer.tile_px = self.tile_px
        scene_cut = self.world._travel_cut if travel_legs is not None else skill.blank_seen or skill.reason == "scene cut" or (cut(skill.before, skill.after) and (self.env.pointer or not choice or affs[choice["i"]].get("verb") not in ("approach", "interact") or skill.scroll == (0, 0)))
        self.pending_cut, self.pending_via, self.pending_key = scene_cut, affs[choice["i"]].get("target") if choice else None, intent
        exit_key, cut_dir = None, None
        row_choice = {"i": choice["i"], **affs[choice["i"]], "id": targets[choice["i"]], "called": True, "text": choice["text"], "why": choice["why"], "intent": intent} if choice else None
        # the action's state, JSON-safe: values used by the outcome tail below
        s = {"action_step": self.step_no + 1, "before_settled": before_set.settled, "before_waited": before_set.waited, "frame": f"frames/{self.step_no + 1:06d}.png", "place": place, "per": per, "reused": reused, "frame_hash": frame_hash, "marked": marked, "observation_stamp": self.observation_stamp,
             "player_fix": player_fix, "options": len(affs), "choice": row_choice, "aff": affs[choice["i"]] if choice else None, "tid": targets[choice["i"]] if choice else None, "target_tile": list(target_tile) if target_tile else None, "target_place": target_place,
             "detail": "" if choice else None, "intent": intent, "unknown": unknown, "scene_cut": scene_cut,
             "exit_key": list(exit_key) if exit_key else None, "unseen_crossing": unseen_crossing, "cut_dir": cut_dir, "travel": travel_legs is not None, "route_len": len(act_route["dirs"]) if act_route else None,
        **({"refused": refused, "fallback": fallback} if refused else {}), "pressed_from": list(pressed_from), "push": self.world._travel_push if travel_legs is not None and choice else (act_route or {}).get("push"), "go_to": f'go_to "{a.action["go_to"]}": not in memory' if a.action and "go_to" in a.action and choice is None else None,
        "frontier_id": (a.action or {}).get("frontier"), "frontier_cell": list(act_route["to"]) if act_route and (a.action or {}).get("frontier") else None,
             "no_action": not a.action, "act": {"place": self.world.place_label(place), "why": a.why, "action": a.action, "replan": bool(getattr(a, "replan", False))},
             "option": {k: picked[k] for k in ("n", "tool", "label", "notes", "state")} if picked else None, "pick_key": picked.get("intent_key") if picked else None, "plan": self._plan_row,
             "probe": None,
             "world": {"cut_dir": cut_dir, "pos": list(self.world.pos), "travelled": skill is self.world._travelled, "travel_open": self.world._travel_open, "current_place": self.world.current_place}}
        try: after_set = wait_settled(self.env)
        except BaseException: self.cached = self.cached_hash = None; raise
        skill, after_set = self._menu_path(skill, affs[choice["i"]].get("path") if choice else None, skillctx, after_set)
        self.world._odo_through = (after_set.frame_stamp or {}).get("frame_seq", self.world.odometer.seq)
        scene_cut |= after_set.blank_seen
        src = s["src"] = self.world.current_place if s["travel"] and self.world.current_place else place  # travel lands leg by leg: a later leg's cut leaves from that leg's place, not the step's first
        spatial = self.world.prepare(skill, src, scene_cut, self.step_no + 1, through=self.world._odo_through)
        scene_cut |= self.world._prepared_scene_cut; exit_key, cut_dir = spatial["exit_key"], spatial["cut_dir"]
        self.pending_cut, self.pending_via, self.pending_key = scene_cut, affs[choice["i"]].get("target") if choice else None, intent
        s.update(scene_cut=scene_cut, exit_key=list(exit_key) if exit_key else None, cut_dir=cut_dir,
                 world={"cut_dir": cut_dir, "pos": list(self.world.pos), "travelled": skill is self.world._travelled, "travel_open": self.world._travel_open, "current_place": self.world.current_place})
        self._mark("settle_after")
        return self._settle(s, skill, after_set, start, calls)
    def _mark(self, name): self._marks.append((name, time.perf_counter()))
    def _phases(self):  # ms spent in each step phase since the previous mark (perceive/plan/act include their model calls)
        marks = getattr(self, "_marks", [])
        return {name: int((t - prev) * 1000) for (_, prev), (name, t) in zip(marks, marks[1:])}
    def _menu_path(self, skill, path, ctx, after_set):
        if not path or skill.status != "done": return skill, after_set
        try:
            with Image.open(self.mem.root.parent / path["snapshot"]) as reference:
                matched = reference.size == after_set.frame.size and changed(reference, after_set.frame) < 1 - VIEW_MATCH
        except (OSError, ValueError): matched = False
        if not matched: return skill, after_set
        entities = path["targets"]
        if not ctx.tile_px or sum(e.get("highlighted") is True for e in entities) != 1 or not any(e.get("name") == path["second"] and e.get("at") is not None for e in entities): return skill, after_set
        second = run_affordance(ctx, {"verb": "select", "target": path["second"]}, {"screen": path["screen_kind"], "entities": entities})
        after_set = wait_settled(self.env)
        skill.inputs += second.inputs; skill.calls += second.calls; skill.scroll = tuple(skill.scroll[i] + second.scroll[i] for i in (0, 1))
        skill.after = after_set.frame; skill.blank_seen |= second.blank_seen; skill.moves.extend(second.moves)
        skill.status, skill.reason, skill.failure, skill.settled = second.status, second.reason, second.failure, second.settled
        return skill, after_set

    def _settle(self, s, skill, after_set, start, calls):
        """Evidence and the row for an action, using its latest after-frame."""
        per, place, choice, aff, tid, intent = s["per"], s["place"], s["choice"], s["aff"], s["tid"], s["intent"]
        scene_cut, cut_dir, exit_key, refused, fallback = s["scene_cut"], s["cut_dir"], tuple(s["exit_key"]) if s["exit_key"] else None, s.get("refused"), s.get("fallback")
        after = after_set.frame; after_mark_eligible = per.get("screen") == "world" and not scene_cut
        player_fix = s["player_fix"]
        try:
            after_per, after_hash, after_reused, _ = self._see(after, place, screen_was_world=after_mark_eligible); after_fix = self.world.fix_player(after_per, after.size); player_fix = player_fix or after_fix
        except BaseException: self.cached = self.cached_hash = None; raise
        modal = {per.get("screen"), after_per.get("screen")} <= {"world", "dialogue", "menu"} and per.get("screen") != after_per.get("screen") and "world" in (per.get("screen"), after_per.get("screen")) and not (skill.blank_seen or skill.reason == "scene cut")
        scene_cut &= not modal
        if not scene_cut and (getattr(skill, "failure", None) or {}).get("stage") == "crossing": self.world.failed_push(skill, place, s["pressed_from"], s.get("push"), self.step_no + 1)
        next_place = self.world.current_place if s["travel"] and not self.world._travel_open else place if modal else self.mem.match_place(after_per, self.step_no + 1, prev=s.get("src", place), cut=scene_cut or self.cut_carry, via=(aff.get("target") if aff else None), exit=exit_key, via_id=tid, frame=after, tile_px=self.tile_px)
        self.world._odo_screen = after_per
        spatial = self.world.after(skill, s.get("src", place), next_place, scene_cut, self.step_no + 1)
        moved = bool(self.tile_px and next_place == place and (s.get("refused") is not None or (getattr(skill, "failure", None) or {}).get("stage") == "route")
                     and max(abs(self.world.pos[i] - s["pressed_from"][i]) for i in (0, 1)) >= 1)
        reach_step, reach_pos = s["action_step"], tuple(self.world.pos)
        for reach in self.mem.rows("reach"):
            tile = tuple(reach.get("tile", ()))
            adjacent_interact = len(tile) == 2 and (aff or {}).get("verb") == "interact" and tuple(s.get("target_tile") or ()) == tile and s.get("target_place") == reach.get("place") and sum(abs(reach_pos[i] - tile[i]) for i in (0, 1)) == 1
            if reach.get("place") == next_place and reach.get("n", 0) and reach_step > reach.get("last", 0) and (reach_pos == tile or adjacent_interact): self.mem.mark_reached(next_place, tile, reach_step)
        self.cut_carry = bool((scene_cut or self.cut_carry) and not (s["travel"] and not self.world._travel_open or not modal and after_per.get("screen") == "world"))
        if next_place != place: self._moved(place, next_place, aff.get("target") if aff else None, self.step_no + 1, intent)
        if skill.scroll != (0, 0) and next_place == place and self.mem.get("places", place).get("state") == "candidate" and self.mem.get("places", place).get("screen") == "world":
            source = self.mem.get("places", place); source["state"] = "place"; self.mem.upsert("places", source)
        world_exit = bool(scene_cut and next_place != place and cut_dir and after_per.get("screen") == "world" and (per.get("screen") == "world" or per.get("screen") == "dialogue" and self.mem.get("places", next_place).get("screen") == "world" and self.world._prepared_forced))
        outcome = effects(per, after_per, skill, place, next_place, place_after_candidate=not world_exit and self.mem.get("places", next_place).get("state") == "candidate", scene_cut=scene_cut and next_place != place)
        route = s.get("refused") is not None or (getattr(skill, "failure", None) or {}).get("stage") in ("route", "interaction")  # never reached the thing (a route stopped short, a choice refused before any press): no evidence about it
        said_step, repeated = None, False
        if choice and tid and not route and after_per.get("screen") != "battle":  # a route or battle that interrupts says nothing about the thing
            new_text = next((t for t in after_per.get("text", []) if t not in per.get("text", [])), "")
            for effect in outcome["effects"]:
                detail = outcome.get("to") if effect == "place_changes" else new_text if effect == "text_appears" else s["detail"] or effect
                normalize = lambda text: " ".join(str(text).replace("▼", "").replace("▶", "").split()).casefold()
                new_reply = normalize(detail)
                said = next((r for r in self.mem.rows("relations") if (r.get("s"), r.get("p")) == (tid, PRED[effect]) and (old_reply := normalize(r.get("o", ""))) and new_reply and (old_reply == new_reply or min(len(old_reply), len(new_reply)) >= 8 and (old_reply.startswith(new_reply) or new_reply.startswith(old_reply)))), None) if effect == "text_appears" else None
                said_step = said["step"] if said else None  # relate() updates the stored row in place
                repeated |= said_step is not None
                rel = self.mem.relate(tid, PRED[effect], str(detail or ""),
                    src=outcome["basis"].get(effect, "model"), step=self.step_no + 1,
                    hit=True if outcome["basis"].get(effect) == "pixel" else None,
                    verb=aff["verb"])
                if said_step is not None:
                    self.mem.upsert("relations", {**rel, "why": f"says the same as before (step {said_step})"})  # a note on the says row, not a new relation kind
                if effect == "text_appears":
                    self.conversation["who"] = f"thing:{tid}"  # the dialogue it starts is that thing's
            if skill.status == "done" and next_place == place and aff.get("verb") in ("interact", "approach"):
                thing = self.world.canon(f"thing:{tid}").split(":", 1)[1]
                for ref in self.world.leads_to(f"thing:{thing}"):
                    self.mem.relate(thing, "leads_to", ref.split(":", 1)[1], src="observed", step=self.step_no + 1, hit=False)
        crossing = self.mem.get("crossings", f"{place}@{exit_key[0]},{exit_key[1]}>{next_place}") if exit_key else None
        unseen_crossing = self.mem.get("crossings", s.get("unseen_crossing")) if s.get("unseen_crossing") else None
        verified_edge = bool((next_place != place and crossing and crossing.get("n") == 1) or (unseen_crossing and unseen_crossing.get("n") == 1))
        if choice and scene_cut and next_place != place:  # a cut to a non-navigable screen is no edge
            if world_exit: self.world.mark_exit(place, cut_dir, next_place, self.world.pos, self.step_no+1)
        row = {"step": self.step_no + 1, "t": time.time(), "place": place, "screen": per.get("screen"), **({"refused": s["refused"], "fallback": s["fallback"]} if s.get("refused") else {}),
            "task": None, "frame": s["frame"], "after": f"frames/{self.step_no+1:06d}_after.png", "options": s["options"],
            "choice": choice, "pred": None, "used": [], "skill": {"status": skill.status, "reason": skill.reason, "inputs": skill.inputs, "calls": skill.calls, "failure": getattr(skill, "failure", None), "settled": getattr(skill, "settled", None), **({"bumps": skill.bumps} if getattr(skill, "bumps", 0) else {})},
            "outcome": outcome, "verdict": "unobservable", "calls": self.model.calls-calls, "ms": int((time.perf_counter()-start)*1000), "shortcut": None,
            "ranker": None, "perception_reused": s["reused"], "frame_hash": s["frame_hash"], "marked": s["marked"],
            "scene_cut": scene_cut, "next_place": next_place, "verified_edge": verified_edge, "view_ids": [], "tile": self.world.pos if self.tile_px else None, "drift_fix": None, "player_fix": player_fix, "entities": self.world.entities, "scroll": list(skill.scroll) if skill.scroll is not None else None, "odometer": self.world.odometer_trace(), "segments": self.world.odometer_segments(), **({"exit": list(exit_key)} if scene_cut and not modal and next_place != place and exit_key else {}),
            "act": s["act"], "option": s["option"], "plan": s["plan"], "probe": s["probe"],
            "observation_status": "settled" if after_set.settled and s.get("before_settled", True) else "timed_out", "execution": skill.status, "action_step": None, **self._provenance(),
            "settle_frames": {"before": s["before_waited"], "after": after_set.waited},
            }
        self.step_no += 1
        screen = self.mem.observe_screen(per, self.step_no)
        if screen and choice and choice.get("verb") == "select":
            before_text = per.get("text", []); before_text = [before_text] if isinstance(before_text, str) else before_text
            after_lines = after_per.get("text", []); after_lines = [after_lines] if isinstance(after_lines, str) else after_lines
            before_text = " ".join(" ".join(map(str, before_text)).split()).casefold()
            new_text = next((t for t in after_lines if (line := " ".join(str(t).split()).casefold()) and line not in before_text), "")
            next_screen = self.mem.observe_screen(after_per, self.step_no) if after_per.get("screen") != "world" else None
            self.mem.screen_reply(screen["id"], choice.get("target"), self.step_no, new_text, next_screen["id"] if next_screen else None, row["after"] if next_screen else None)
        after.save(self.mem.root.parent / row["after"])
        self.world.learn_outcomes(getattr(skill, "moves", []), place, self.step_no, after_per.get("screen"), next_place)
        drift_fix = self.world.observe_after(after_per, after, after_reused, next_place, after.size, self.step_no, skill=skill)
        closed = self.notebook.observe(self.step_no, f"place:{next_place}" if next_place else None, region=self.world.region)
        self._closed(closed, self.step_no)
        first_visit = (self.mem.get("places", next_place) or {}).get("first") == self.step_no
        explore_wall = bool(choice and aff.get("target") == "unexplored" and str(intent).startswith(f"{place}|approach|explore:{place}:") and walls_written(self.mem, place, self.step_no))
        novel = bool(closed) or self.world.novel > 0 or verified_edge or explore_wall or (next_place != place and first_visit)
        idle = bool((choice or s.get("pick_key")) and not skill.inputs and skill.status == "done")  # a picked option that sent no input yet "succeeded" did nothing: a failure of that option, so the menu changes (blocked/failed keep their own reason)
        idle |= bool(choice and skill.status == "done" and next_place == place and not scene_cut and sum((r.get("choice") or {}).get("intent") == intent and r.get("frame_hash") == s["frame_hash"] and r.get("execution") == "done" for r in self.recent) >= 2)  # the same action from the same screen for the third time in five steps changed nothing that lasts
        idle |= repeated  # this reply said the same thing as before
        v = "progress" if closed else "failed" if idle else action_result(skill.status, outcome["effects"], novel, moved=moved) if choice else "unobservable"
        row["verdict"] = v
        row["tile"], row["drift_fix"] = self.world.pos if self.tile_px else None, list(drift_fix) if drift_fix else None
        row["self_spot"], row["self_locked"] = self.world.self_spot, self.world._self_from_motion
        fresh_text = self._learn(after_per.get("text", []), per.get("text", []), self.step_no, next_place, after_per.get("screen"))
        self.place, self.prev, self.prev_frame, self.cached, self.cached_hash = next_place, after_per, after, after_per, after_hash
        self.prev_frame_mark_eligible = after_mark_eligible
        self.pending_cut, self.pending_via, self.pending_key = False, None, None; reason = self.stuck.update({**row, "fresh_text": fresh_text})
        if any(at == self.step_no and dst == next_place for at, dst in self.new_places): self.stuck.progress()  # world progress only (Stuck.update counts first-time edges itself); text and repeat crossings never count
        if reason == "no_progress": self._event("T4", "stuck: no_progress", self.step_no)
        self.repair_pending = self.parse_failed and self.empty_streak >= 8 and not self.repair_used; self.repair_used |= self.repair_pending
        if s["unknown"]: reason = "player position unknown"
        self.cause = None
        if choice is not None:
            verb, target = aff.get("verb"), aff.get("target") or ""
            last = next((r for r in reversed(self.recent) if (r.get("choice") or {}).get("intent") == intent), {})
            failed = s.get("refused") is not None or v in ("failed", "no_change") or skill.status in ("blocked", "failed") and last.get("execution") in ("blocked", "failed")  # a repeated blocked intent fails even when it revealed cells
            pressed_from = tuple(s["pressed_from"])
            d = fallback or (next((x.upper() for x in target.split() if x.upper() in DIRS), None) if verb == "buttons" else None)  # a press aims at the tile it faces
            ahead = (pressed_from[0] + DIRS[d][0], pressed_from[1] + DIRS[d][1]) if d else None
            thing = tid or next((r["id"] for r in self.mem.rows("entities") if r.get("place") == place and r.get("tile") and tuple(r["tile"]) == ahead), None)
            if failed:
                prior = self.fails.get(intent) or {}
                stage, step_dir = ("route" if refused else (getattr(skill, "failure", None) or {}).get("stage")), (getattr(skill, "failure", None) or {}).get("direction")
                reuse = refused and prior.get("avoid")  # a refusal on a first attempt has no held tile yet
                held = tuple(prior["avoid"]) if reuse else (self.world.pos[0] + DIRS[step_dir][0], self.world.pos[1] + DIRS[step_dir][1]) if step_dir in DIRS else None  # the tile a route stopped at
                if stage == "route" and s.get("target_tile") and not fallback:
                    self.mem.mark_unreached(s.get("target_place") or place, s["target_tile"], held or self.world.pos, s["action_step"])
                blocker = prior.get("blocker") if reuse else next((r["id"] for r in self.mem.rows("entities") if r.get("place") == place and r.get("tile") and held and tuple(r["tile"]) == held and r["id"] != tid), None) if stage == "route" else None
                self.cause = failure_cause(intent, f"{verb} {target}".strip(), stage, skill.reason or ("no change" if "no_change" in outcome.get("effects", []) else f"verdict {v}"), held if stage == "route" else None, blocker)
                f = self.fails.setdefault(intent, {"n": 0}); f.update(n=f["n"] + 1, why=("same reply" if repeated else "did nothing" if idle else skill.reason or f"verdict {v}")[:40], step=self.step_no, act=f"{verb} {target}".strip())
                if s.get("frontier_id") and s.get("frontier_cell"):
                    cell = tuple(s["frontier_cell"]); f["failed_tile"] = list(cell)
                    failed = {tuple(c) for c in f.get("failed_tiles", [])} | {cell}
                    f["failed_tiles"] = [list(c) for c in sorted(failed)]
                if stage == "route" and blocker and held and not refused and blocker != tid: f.update(avoid=list(held), blocker=blocker)  # the next route goes around it
                if thing and not route: self.mem.relate(thing, PRED["no_change"], "", src="observed", step=self.step_no, hit=False, verb=verb)  # the thing itself is contradicted; never deleted
            elif not (moved and skill.status in ("blocked", "failed")):
                if intent in self.fails and not str(self.fails[intent].get("why", "")).endswith(": cycle"): self.fails.pop(intent)  # a success clears this intent's own counter, never another's
                if thing and (failure := next((r for r in self.mem.rows("relations") if (r.get("s"), r.get("p"), r.get("o")) == (thing, PRED["no_change"], "")), None)):
                    self.mem.upsert("relations", {**failure, "con": 0, "ev": [], "state": "live"})  # clear the no-change relation in place
        elif idle:  # the picked option never became an action (an unresolved go_to): count it under the option's own key
            f = self.fails.setdefault(s["pick_key"], {"n": 0}); f.update(n=f["n"] + 1, why="did nothing", step=self.step_no, act=s["option"]["label"])
        if s["go_to"]: reason = s["go_to"]
        if s["no_action"] and not reason: reason = "your last reply had no valid action, so nothing happened: use one of the action shapes"
        self.flags = [x for x in (reason, f"last action {skill.status}: {skill.reason}" if skill.status != "done" else None, f"cause: {self.cause}" if self.cause else None) if x]
        self.planner_evidence.append({"step": row["step"], "place": place, "target": (aff or {}).get("target"), "verdict": v})
        self.planner_evidence = self.planner_evidence[-40:]
        row.update(self._observation_fields(s.get("observation_stamp")))
        if self.live_invalidation_reason: row["live_invalidation_reason"] = self.live_invalidation_reason; self.live_invalidation_reason = None
        self._mark("after"); row["phases"] = self._phases()
        self.trace.write(row); self.recent = [*self.recent, row][-5:]
        return row
    def _hold_row(self, frame, place, start, calls, **fields):
        """A no-input row when the live observation is stale."""
        step = self.step_no + 1
        row = {"step": step, "t": time.time(), "place": place, "screen": None, "task": None, "frame": frame, "after": None, "options": None,
            "choice": None, "pred": None, "used": [], "skill": None, "outcome": None, "verdict": "unobservable", "calls": self.model.calls - calls, "ms": int((time.perf_counter() - start) * 1000),
            "shortcut": None, "ranker": None, "perception_reused": False, "frame_hash": None, "marked": False, "scene_cut": False, "next_place": place, "verified_edge": False,
            "view_ids": [], "tile": self.world.pos if self.tile_px else None, "drift_fix": None, "player_fix": False, "entities": self.world.entities, "scroll": None, "odometer": self.world.odometer_trace(), "segments": self.world.odometer_segments(),
            "act": None, "option": None, "plan": None, "probe": None, "observation_status": "pending", "execution": None, "action_step": None, **self._provenance(),
            **self._observation_fields(), **({"live_invalidation_reason": self.live_invalidation_reason} if self.live_invalidation_reason else {}), **fields}
        self.live_invalidation_reason = None
        self.step_no = step; self.trace.write(row); return row
    def _provenance(self):
        """Row fields tying a row to its invocation and to the model calls made during its outer step."""
        end = getattr(self.model, "seq", None)
        call_ids = [] if end is None or self._seq0 is None else list(range(self._seq0 + 1, end + 1))
        return {"invocation": self.invocation, "call_ids": call_ids, **({"provenance_incomplete": True} if self.provenance_incomplete else {})}
    def _learn(self, texts, seen, step, place, screen="world"):
        """Store new game text and log dialogue once when its screen sequence ends."""
        place_row = self.mem.get("places", place) if place else None
        if (self.cut_carry and screen != "world" and self.conversation["lines"]
                and "split" not in self.conversation and place_row and place_row.get("screen") == "world"):
            # A cut-start has no open lines; a line merged with the old tail stays on this side.
            # one split per conversation; track segments if a dialogue spans multiple cuts.
            self.conversation["split"] = len(self.conversation["lines"])
        known = {_key(r.get("text", "")) for r in self.mem.rows("knowledge")}
        fresh = [t for t in texts if t not in seen and _key(t) not in known]
        for text in (t for t in texts if t not in seen): self.mem.know(text, src="game_text", step=step)
        pending_place = self.cut_carry and screen == "world" and place == self.conversation["place"]
        if self.conversation["lines"] and not pending_place and (screen != self.conversation.get("screen", screen) or place != self.conversation["place"]):  # a conversation ends when its screen kind or place changes (dialogue -> menu, not only -> world)
            self._flush_conversation(step, place)
        if screen in ("menu", "title", "keyboard", "other"): return bool(fresh)  # non-dialogue, non-world text is knowledge only: no conversation, no trigger
        if screen == "world":
            self.conversation.pop("who", None)  # back in the world with no dialogue: nothing was said by the thing last touched
            if fresh:
                self.text_replan = False
                self.text_for_trigger = " / ".join(fresh)
                for text in fresh: self.notebook.heard(step, None, self.world.place_label(place) if place else "?", text, at=list(self.world.pos), place=place)
                self._event("T1", f"new game text: {self.text_for_trigger[:200]}", step)
            return bool(fresh)
        if not self.conversation["lines"]:
            self.text_replan = False
            self.conversation.update(place=place, screen=screen, at=list(self.world.pos))
        lines = self.conversation["lines"]
        for text in fresh:
            line = " ".join(str(text).replace("▼", "").replace("▶", "").split())
            if not line: continue
            if lines and (line.startswith(lines[-1]) or lines[-1].startswith(line)): lines[-1] = max(lines[-1], line, key=len)
            elif lines:
                previous = lines[-1]
                overlap = next((n for n in range(min(len(previous), len(line)), 0, -1) if previous[-n:] == line[:n]), 0)
                if overlap: lines[-1] = previous + line[overlap:]
                else: lines.append(line)
            else: lines.append(line)
        return bool(fresh)

    def _flush_conversation(self, step, resolved_place=None):
        lines = self.conversation["lines"]
        if not lines: return
        joined = " ".join(lines)
        def speaker_matches(text):
            return [m for m in re.finditer(r"(?<!\S)([A-Z][A-Za-z.' -]{0,19}):\s", text) if sum(c.isalpha() for c in m.group(1)) >= 2]
        def segment(text):
            if not text.strip(): return []
            matches = speaker_matches(text)
            parts = ([(None, text[:matches[0].start()].strip())] if matches and text[:matches[0].start()].strip() else [])
            return parts + ([(m.group(1), text[m.end():matches[i+1].start() if i+1 < len(matches) else len(text)].strip()) for i, m in enumerate(matches)] if matches else [(None, text)])
        place = self.conversation["place"]
        split = self.conversation.get("split")
        divided = split is not None and resolved_place != place and resolved_place is not None and not self.cut_carry
        if divided:
            old_segments, new_segments = segment(" ".join(lines[:split])), segment(" ".join(lines[split:]))
            last_speaker = next((speaker for speaker, _ in reversed(old_segments) if speaker), None)
            if new_segments and new_segments[0][0] is None and last_speaker:
                new_segments[0] = (last_speaker, new_segments[0][1])
            segments = old_segments + new_segments
        else:
            segments = segment(joined)
        speakers = {speaker for speaker, _ in segments if speaker}
        who = self.conversation.get("who")
        kind, _, ident = (who or "").partition(":")
        if len(speakers) == 1 and kind == "thing" and self.world._actor(ident, {}): self.mem.call(ident, next(iter(speakers)), step)
        joined_matches = speaker_matches(joined)
        if joined_matches and joined_matches[0].start() == 0: joined = joined[joined_matches[0].end():].lstrip()
        self.text_for_trigger = joined
        old_count = len(old_segments) if divided else len(segments)
        for i, (speaker, text) in enumerate(segments):
            is_new = divided and i >= old_count
            heard_place = resolved_place if is_new else place
            at = list(self.world.pos) if is_new else self.conversation.get("at")
            self.notebook.heard(step, speaker, self.world.place_label(heard_place) if heard_place else "?", text, who=who, at=at, place=heard_place)
        self._event("T1", f"new game text: {joined[:200]}", step)
        self.conversation = {"place": None, "lines": []}
    def _screen_route(self, place, t, push, avoid=(), *, beside=False):  # to an on-screen entity at tile t; an actor holds its tile, so stop beside it, facing it; avoid: tiles a route blocker held
        occupied = self.world.occupied(place)
        if not beside and t not in occupied:
            dirs = route(self.mem, place, self.pos, t, occupied=occupied | set(avoid))
            return {"dirs": dirs, "push": push} if dirs is not None else None
        found = self.world.beside(place, self.pos, t)
        return {"dirs": found[2] + [found[1]], "push": push} if found else None
    def _approach_route(self, place, entity, player, proj, intent, *, beside=False, push=None, onto=False):
        t = proj(entity.get("at")) if entity and self.tile_px and player else None
        held = (self.fails.get(intent) or {}).get("avoid")
        if t is not None and not beside and not onto and entity.get("kind", "").casefold() == "exit":
            tx, ty = t
            exits = []
            for row in self.mem.rows("tiles"):
                if row.get("place") != place: continue
                edge = row.get("exit") or {}; direction = edge.get("dir")
                dx, dy = DIRS.get(direction, (0, 0)); vx, vy = tx - row["x"], ty - row["y"]
                if direction not in DIRS or max(abs(vx-dx), abs(vy-dy))>1: continue
                dirs = route(self.mem, place, self.pos, (row["x"], row["y"]), occupied=self.world.occupied(place) | ({tuple(held)} if held else set()))
                if dirs is not None: exits.append((len(dirs), dirs, direction))
            if exits and push is None:
                _, dirs, push = min(exits)
                return t, {"dirs": dirs, "push": push}, False
        push = push or (next(iter(push_dirs(self.mem, place, t, entity.get("placement"))), None) if t is not None else None)
        result = self._screen_route(place, t, None if onto else push, [tuple(held)] if held else (), beside=beside) if t is not None and (push or beside or onto) else None
        return t, result, bool(t is not None and result is None or beside and t is None)
    def _unexplored(self, place, d=None, frontier_id=None):
        if frontier_id:
            row = self.mem.get("entities", frontier_id) or next((r for r in self.world._listed_frontiers(place) if r.get("id") == frontier_id), {})
            history = self.fails.get(self._fail_key(place, "approach", "unexplored", ref=f"explore:{place}:{frontier_id}")) or {}
            failed = {tuple(c) for c in [*history.get("failed_tiles", []), history.get("failed_tile")] if c}
            cells = [tuple(c) for c in row.get("cells", []) if tuple(c) not in failed]
            if row.get("_dirs") and cells:
                return {"dirs": row["_dirs"], "steps": len(row["_dirs"]), "to": cells[0], "frontier": frontier_id}
            paths = [(route(self.mem, place, self.world.pos, cell, occupied=self.world.occupied(place)), cell) for cell in cells]
            paths = [(path, cell) for path, cell in paths if path is not None]
            if paths:
                dirs, target = min(paths, key=lambda item: (len(item[0]), item[1]))
                return {"dirs": dirs, "steps": len(dirs), "to": target, "frontier": frontier_id}
        routes = self.world.explore_dirs(place, self.fails)
        return routes.get(d) if d is not None else min(routes.values(), key=lambda row: len(row["dirs"]), default=None)
    def _ground_far(self, ref, since):
        if not self.tile_px or not self.world.size: return False
        place = str(ref).partition(":")[2]
        here = tuple(self.world.pos)
        row = self.mem.get("tiles", f"{place}@{here[0]},{here[1]}")
        if not row or type(row.get("first")) is not int or row["first"] < since: return False
        old = [r for r in self.mem.rows("tiles") if r.get("place") == place and (type(r.get("first")) is not int or r["first"] < since)]
        if not old: return False
        half = [self.world.size[i] // self.tile_px // 2 for i in (0, 1)]
        # per-tile distance, not reachability; path distance needs a reliable explored map.
        return all(any(abs(here[i] - r[("x", "y")[i]]) >= half[i] for i in (0, 1)) for r in old)
    def _live(self, frame, place, per, choice, a):
        """The decision before it is acted on, for scripts/watch_run.py; the trace row only lands after the skill and verification."""
        root = self.mem.root.parent; name = f"frames/{self.step_no+1:06d}.png"
        (root / "frames").mkdir(parents=True, exist_ok=True); frame.save(root / name)
        live = {"step": self.step_no + 1, "t": time.time(), "frame": name, "place": place, "screen": per.get("screen"), "entities": self.world.entities,
                "choice": choice or None, "act": {"place": self.world.place_label(place), "why": a.why, "action": a.action}, "plan": self._plan_row, "self_spot": self.world.self_spot}
        try: (root / "live.tmp").write_text(json.dumps(live, default=str), encoding="utf-8"); os.replace(root / "live.tmp", root / "live.json")
        except OSError: pass  # a reader holding live.json on Windows; the trace row still lands
    def _retire_frontiers(self, step):
        for row in self.mem.rows("entities"):
            if row.get("kind") != "frontier" or row.get("src") != "map" or row.get("status") != "open": continue
            place = row.get("place")
            key = self._fail_key(place, "approach", "unexplored", ref=f"explore:{place}:{row['id']}")
            n = (self.fails.get(key) or {}).get("n", 0)
            if n >= 3:  # the 3 is a fixed cap, the same as other attempt counts here.
                self.mem.upsert("entities", {**row, "status": "resolved", "retired": True,
                    "resolved_step": step, "reason": f"tried {n}×, no way through"})
    def _fail_key(self, place, verb, target, ref=None):
        """The intent key (World's fail_key): place | family | the resolved entity, exit or place (ref), else the target's name."""
        return fail_key(place, verb, target, self.env.inputs(), ref)
    def _update_region(self, place, step):
        previous = self.world.region
        regions, current = self.world.update_region(place, step)
        old_key = (previous.get("place"), previous.get("id")) if isinstance(previous, dict) else None
        new_key = (current.get("place"), current.get("id")) if isinstance(current, dict) else None
        if not self._region_initialized:
            if not regions:
                return
            self._region_initialized = True
            if current and not current.get("visits", 0):
                current.update(visits=1, first=step, last=step)
                self.mem.upsert("entities", current)
            return
        if old_key == new_key:
            return
        if previous and not current:
            self.notebook.note(step, f"left {previous['label']} for open ground")
        if not current:
            return
        if current.get("visits", 0) == 0:
            current.update(visits=1, first=step, last=step)
            self._event("T2", f"arrived somewhere new: {current['label']} in {self.world.place_label(place)}", step)
            self.new_places.append((step, current["id"]))
            self.stuck.progress()
        else:
            current.update(visits=current["visits"] + 1, last=step)
            self.notebook.note(step, f"went into {current['label']}")
        self.mem.upsert("entities", current)

    def _moved(self, src, dst, via, step, key=None):
        label = self.world.place_label
        self.notebook.note(step, f"went from {label(src)} to {label(dst)}" + (f" via {via}" if via else ""))
        self.moves = [*self.moves, [step, src, dst, via or "", key]][-6:]
        if (self.mem.get("places", dst) or {}).get("visits", 0) <= 1 and not any(place == dst for _, place in self.new_places):
            self._event("T2", f"arrived somewhere new: {label(dst)}", step)
            self.new_places.append((step, dst))
    def _goal_text(self):
        quest = next((q for q in self.notebook.data["quests"] if q.get("status") == "open"), None)
        return str(quest.get("text", "")) if quest else ""

    def _step_done(self, quest, result, step):
        if not self.quest_steps or not quest or not getattr(result, "step_done", False) or not self.notebook.mark_step_done(quest["key"], step): return False
        if quest.get("reached"): self._closed([quest["key"]], step)
        return True
    def _event(self, kind, text, step):  # T4 and T5 wait at most once
        if kind in ("T1", "T2", "T3"): self.t5_armed = True
        if kind in ("T4", "T5") and any(e["kind"] == kind for e in self.events): return
        self.events.append({"kind": kind, "text": text, "step": step, **({"replan": self.text_replan} if kind == "T1" else {})})
    def _observe_left_actor(self, place, step):
        quest = self.notebook.focused_quest()
        target = quest.get("target") if quest else None
        actor = self.mem.get("entities", str(target).partition(":")[2]) if isinstance(target, str) and target.startswith("thing:") else None
        if actor and actor.get("note") == f"left: step {step}":
            closed = self.notebook.observe(step, f"place:{place}" if place else None, region=self.world.region)
            self._closed(closed, step)

    def _closed(self, keys, step):
        if not keys: return
        quest = next((q for q in self.notebook.data["quests"] if q.get("key") in keys and q.get("reached")), None)
        if quest:
            reached = quest["reached"]
            target = reached.get("target")
            label = self.world.label(target) if target else "target"
            text = f"quest {quest['key']} target reached: {label} {reached.get('reason')}"
            row = self.mem.get("entities", target.partition(":")[2]) if target and target.startswith("thing:") else None
            row = row or {}
            if reached.get("reason") == "explored":
                next_rows = [self.mem.get("entities", ident) for ident in row.get("continues", [])]
                next_rows = [r for r in next_rows if r and r.get("status") == "open"]
                if next_rows:
                    follow = min(((route(self.mem, row.get("place"), tuple(row.get("tile", self.world.pos)), tuple(r["tile"])) or [], r) for r in next_rows), key=lambda item: (len(item[0]), item[1]["id"]))
                    text += f"; map continues at {self.world.label('thing:' + follow[1]['id'])}, {len(follow[0])} further"
            if target == "unexplored":
                place = self.world.current_place
                offset = self.world._way_in_offset(place) if place else None
                if offset:
                    text += f": reached new ground {offset} of where you came in"
                    text += f", still in {self.world.place_label(place)}" if reached.get("reason") == "new ground" else f" into {self.world.place_label(place)}"
            text += f'; is "{quest["text"]}" achieved? answer done why, or give it new target'
        else:
            text = f"quest {', '.join(keys)} target reached"
        self._event("T3", text, step); self.stuck.progress(); self.moves = []
    def _evidence(self):
        since = self.last_plan or 0
        rows = [r for r in self.planner_evidence if r.get("step", 0) > since]
        if not rows: rows = [r for r in self.recent if r.get("step", 0) > since]
        places = [label for at, place in self.new_places if at > since for label in [(self.mem.get("entities", place) or {}).get("label") if (self.mem.get("entities", place) or {}).get("kind") == "region" else self.world.place_label(place)]]
        tried = {}
        for row in rows:
            choice = row.get("choice") or {}
            target = row.get("target") or choice.get("target") or choice.get("go_to")
            if target:
                counts = tried.setdefault(self.world.place_label(row.get("place")), {}).setdefault(str(target), {})
                outcome = str(row.get("verdict") or "tried")
                counts[outcome] = counts.get(outcome, 0) + 1
        failed = [f"{self.world.place_label(str(key).split('|', 1)[0])}: {value.get('act') or key} -> {value.get('why', 'failed')} x{value.get('n', 1) - self.fail_baseline.get(key, 0)}"
                  for key, value in self.fails.items() if value.get("n", 0) > self.fail_baseline.get(key, 0)]
        moved = {}
        for at, src, dst, via, *_ in self.moves:
            if at <= since: continue
            exits = moved.setdefault(self.world.place_label(src), {})
            exits[via or "unknown"] = exits.get(via or "unknown", 0) + 1
        def fit(label, items, cap, sep=", "):  # whole entries newest first within cap characters; if none fits, the newest cut with …
            kept, n = [], len(label) + 1
            for item in items:
                if n + len(item) > cap: break
                kept.append(item); n += len(item) + len(sep)
            if not kept and items: kept = [items[0][:max(0, cap - len(label) - 2)] + "…"]
            return f"{label} {sep.join(kept) or 'none'}"
        dump = lambda k, v: f"{k}:{json.dumps(v, ensure_ascii=False, separators=(',', ':'))}"
        lines = [fit("new places:", places[::-1], 60), fit("tried by place:", [dump(k, v) for k, v in reversed(tried.items())], 100),
                 fit("moves:", [dump(k, v) for k, v in reversed(moved.items())], 60), fit("failed attempts:", failed[::-1], 100, "; "),
                 f"steps since last progress: {self.stuck.progress_n} (stall at {STALL * 2 ** self.stuck.u})"]
        lines = [line for line in lines if line]
        while len("\n".join(lines)) > 600: lines.pop()
        return "\n".join(lines)
    def _plan_trigger(self, per):
        """Replan after the three-step floor with an event waiting; T1 waits during dialogue or battle, and no open quest queues one."""
        if self.notebook.focus is None and self.t5_armed: self._event("T5", "no open quest", self.step_no + 1); self.t5_armed = False
        eligible = [e for e in self.events if e["kind"] != "T1" or e.get("replan")]
        if not eligible: return None
        if self.last_plan is not None and self.step_no + 1 - self.last_plan < 3 and all(e["kind"] in ("T2", "T4") for e in eligible): return None
        if not any(e["kind"] != "T1" or per.get("screen") in ("world", "menu", "keyboard") for e in eligible): return None
        return "; ".join(e["text"] for kind in ("T3", "T1", "T2", "T5", "T4") for e in self.events if e["kind"] == kind)
    def state(self):
        state = {"step": self.step_no, "place": self.place, **self.world.state(), "tile_px": self.tile_px, "move_frames": self.move_frames, "stuck": self.stuck.state(), "perception": self.cached, "frame_hash": self.cached_hash, "perception_marked": self.cached_marked, "frame_mark_eligible": self.prev_frame_mark_eligible, "perception_version": self.cached_version, "parse_failed": self.parse_failed, "empty_streak": self.empty_streak, "repair_used": self.repair_used, "repair_pending": self.repair_pending, "pending_cut": self.pending_cut, "cut_carry": self.cut_carry, "pending_via": self.pending_via, "pending_key": self.pending_key, "flags": self.flags, "excursion": self.mem.excursion, "unplaced": self.mem.unplaced, "provenance_incomplete": self.provenance_incomplete, "planner": {"last": self.last_plan, "events": self.events, "t5_armed": self.t5_armed, "fails": self.fails, "moves": self.moves, "new_places": self.new_places, "planner_evidence": self.planner_evidence, "fail_baseline": self.fail_baseline, "conversation": self.conversation, "text_for_trigger": self.text_for_trigger, "text_replan": self.text_replan, "cause": self.cause}}
        if self.observation_stamp: state["observation_stamp"] = self.observation_stamp
        return state
    def restore(self, state):
        provenance = state.get("provenance") or {}
        self.provenance_incomplete = bool(state["provenance_incomplete"]) if "provenance_incomplete" in state else bool(provenance["incomplete"]) if "incomplete" in provenance else "modes" not in state
        self.step_no, self.place = int(state.get("step", 0)), state.get("place")
        self.observation_stamp = state.get("observation_stamp")
        self.tile_px, self.move_frames = state.get("tile_px"), int(state.get("move_frames", 16))
        self.world.tile_px = self.world.odometer.tile_px = self.tile_px; self.world.restore(state)
        self.world.current_place = self.world.current_place or self.place  # a restored planner resolves map handles (frontiers) before the next observation
        self.world.odometer.reset(); self.world._odo_px = (0, 0); self.world._prepared_segments = []
        self.stuck.restore(state.get("stuck", {})); self.prev = state.get("perception"); self.prev_frame = self.env.screenshot()
        self.prev_frame_mark_eligible = state.get("frame_mark_eligible")
        digest = hashlib.sha256(self.prev_frame.tobytes()).hexdigest()
        self.cached, self.cached_hash, self.cached_marked, self.cached_version = state.get("perception"), state.get("frame_hash"), bool(state.get("perception_marked", False)), state.get("perception_version")
        self.parse_failed, self.empty_streak, self.repair_used, self.repair_pending = bool(state.get("parse_failed")), int(state.get("empty_streak", 0)), bool(state.get("repair_used")), bool(state.get("repair_pending")); self.pending_cut, self.pending_via, self.pending_key = bool(state.get("pending_cut")), state.get("pending_via"), state.get("pending_key"); self.cut_carry = bool(state.get("cut_carry")); self.flags = state.get("flags", [])
        planner = state.get("planner") or {}; self.last_plan = planner.get("last")
        self.fails, self.moves = planner.get("fails") or {}, planner.get("moves") or []
        self.events, self.t5_armed = [dict(e) for e in planner.get("events", [])], planner.get("t5_armed", False)
        self.new_places = planner.get("new_places") or []
        self.planner_evidence = planner.get("planner_evidence") or []
        self.fail_baseline = planner.get("fail_baseline", {key: value.get("n", 0) for key, value in self.fails.items()} if self.last_plan is not None else {})
        self.conversation, self.text_for_trigger = planner.get("conversation") or {"place": None, "lines": []}, planner.get("text_for_trigger", "")
        self.text_replan = bool(planner.get("text_replan", False))
        self.cause = planner.get("cause")
        self.mem.excursion, self.mem.unplaced = state.get("excursion"), state.get("unplaced")
        if self.cached_version != self.prompt_version or digest != self.cached_hash: self.cached = self.cached_hash = None; self.cached_marked = False
