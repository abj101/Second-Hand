"""Offline gate for fix packet Z on runs/v3_ladder_v3all_s1 (read-only), no model calls:
A. lead lines at decision 60 under the name rule (no 'they', no '? house');
B. the reviewer's recorded replies replayed through the new goal rule, and the prompt at decision 66 holding the last 3 texts;
C. a headless replay from checkpoint 000065 (emulator only): explore sweeps with the real act/map/card code until a text turns the player back; then the edge, the untried list and the card are checked.
  python scripts/z_offline.py [RUN]   ->  .tmp/v3/z/offline.json"""
import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from player import act, card, know, review, run as prun  # noqa: E402
from player.review import Reviewer, propose  # noqa: E402

RUN = Path(sys.argv[1] if len(sys.argv) > 1 else Path(prun.runs_dir()) / "v3_ladder_v3all_s1")
rows = lambda p: [json.loads(l) for l in (RUN / p).read_text(encoding="utf-8").splitlines() if l.strip()]
out = {}

# A. lead lines at decision 60
tmp = Path(tempfile.mkdtemp()); leads = json.loads((RUN / "memory/leads.json").read_text(encoding="utf-8"))
typed = {rows("truth.jsonl")[59]["player_name"]}  # the evaluator knows the typed name from RAM; the agent learns it from the text field it typed into
at60 = [l for l in leads if l["step"] <= 60 and not (l["status"] == "closed" and l.get("evidence", {}).get("step", 999) <= 60)]
rv = Reviewer(tmp, "z"); rv.leads = [{**l, "status": "open"} for l in at60]
old, new = [l["target"] for l in rv._open() if review.okname(l["target"])], [l["target"] for l in rv.live(typed)]
out["leads_at_60"] = {"old_rule_targets": old, "new_rule_targets": new, "typed": sorted(typed), "no_they": "they" not in new, "no_question_house": not any("? house" in l["quote"] for l in rv.live(typed))}

# B. goal replay and the reviewer prompt at 66
texts = [t for t in rows("memory/texts.jsonl")]
calls = [c for c in rows("calls.jsonl") if c["role"] == "review" and c["user"].startswith("New game text")]
rv2 = Reviewer(Path(tempfile.mkdtemp()), "z"); goals = {}
for c in calls:
    n = c["step"]; data = c["response"]; data = json.loads(data) if isinstance(data, str) else dict(data); extra = {}
    review._ask = lambda *a, _d=data, **k: _d
    propose(SimpleNamespace(), [t["text"] for t in texts if t["step"] <= n], [t["text"] for t in texts if t["step"] == n], [], [], None, (), extra)
    if extra.get("goal"): rv2.goal = extra["goal"]
    goals[n] = rv2.goal
out["goal_replay"] = {"note": "the recorded replies were given under the old prompt and held no goal at 64-67; the new prompt carries the last 3 texts (checked below); keeping the old goal on an empty reply is a unit test", **{n: goals[n] for n in goals if 60 <= n <= 72}}
seen = []; review._ask = lambda m, role, system, user, *a, **k: seen.append(user) or {}
propose(SimpleNamespace(), [t["text"] for t in texts if t["step"] <= 66], [t["text"] for t in texts if t["step"] == 66], [], [], None, (), {})
out["prompt_66_has_choose"] = any("Choose!" in line for line in seen[0].split("Last 3 texts (for the goal):")[1].splitlines())

# C. headless replay from checkpoint 000065
from agent.env_pyboy import PyBoyEnv, find_rom  # noqa: E402
from player.journal import Journal  # noqa: E402
from player.letters import Letters  # noqa: E402
from player.looks import LookTable  # noqa: E402
from player.map import Map  # noqa: E402
from player.senses import Senses  # noqa: E402
work = Path(tempfile.mkdtemp()); shutil.copy2(RUN / "looks.jsonl", work / "looks.jsonl"); shutil.copy2(RUN / "letters.jsonl", work / "letters.jsonl")
looks = LookTable(work / "looks.jsonl", "z"); env = PyBoyEnv(find_rom(), state=str(RUN / "checkpoint/000065/pyboy.state"))
s = prun.Sensed(env, Senses(), None, Map(work / "memory", looks), looks, Letters(work / "letters.jsonl"), Journal(work / "memory/journal.jsonl"), {}, [], "Make progress in the game.", 0)
env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0)
log, turned_at, bounces = [], None, 0
try:
    for n in range(1, 31):
        s.step = n; prun._observe(s); act.settle_text(env, s)
        if s.view.layout != "open" or not s.map.area: s.map.see(s.view, n) if s.view.layout == "open" else None; log.append({"n": n, "skip": s.view.layout}); continue
        opts = card.options(s); before = [o.text for o in opts][:3]
        pick = next((o for o in opts if o.kind in ("explore", "frontier")), opts[0])
        wake = act.carry_out(env, s, pick)
        turned = [(e.pos, e.dir, e.back) for e in s.map.edges.values() if s.map.turned(e.area, e.pos, e.dir)]
        log.append({"n": n, "pick": pick.text[:60], "keys": "".join(k[0] for k in wake.presses), "wake": wake.kind, "detail": wake.detail[:90], "turned": turned, "cards_top": before})
        if turned and turned_at is None:
            turned_at = n
            after = card.options(s); text = card.card(s, after)
            out["after_bounce"] = {"decision": n, "turned_edge": [list(map(str, t)) for t in turned], "untried_has_it": any((u[1], u[2]) == (turned[0][0], turned[0][1]) for u in s.map.untried()),
                                   "options": [o.text[:90] for o in after], "card_has_turned_line": "turned back" in text, "turned_line": [l for l in text.splitlines() if "turned back" in l]}
            break
finally: env.close()
out["replay"] = log; out["bounced"] = turned_at is not None
out["pass"] = bool(out["leads_at_60"]["no_they"] and out["leads_at_60"]["no_question_house"] and out["prompt_66_has_choose"] and (not out["bounced"] or (not out["after_bounce"]["untried_has_it"] and out["after_bounce"]["card_has_turned_line"])))
Path(".tmp/v3/z").mkdir(parents=True, exist_ok=True); Path(".tmp/v3/z/offline.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
print(json.dumps({k: v for k, v in out.items() if k != "replay"}, ensure_ascii=False, indent=1, default=str)); print(*[json.dumps(r, ensure_ascii=False)[:230] for r in log], sep="\n")
