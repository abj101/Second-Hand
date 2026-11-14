"""Quests: a line with no quote marks of ours, the wants the words back, the closes the words show, and the focus and targets code measures."""
from types import SimpleNamespace

from player import card
from player.quest import Quests
from tests.player.screens import sensed


def qs(tmp_path, goal="Leave the lab."):
    return Quests(tmp_path / "memory", goal=goal)


def ev(said=("OAK: choose one of them!",), **more):
    return {"said": [{"text": t, "opened_by": "facing", "faced": "person", "speaker": "OAK" if t.startswith("OAK:") else "",
                      "area": "a1", "pos": [0, 0], "faced_cell": []} for t in said],
            "did": "press A", "then": "moved on", "arrived": None, "refused": [], "dead": 0, "stuck": False, **more}


def want(quote, objective="do it"): return {"quote": quote, "objective": objective}


def wants(*w): return {"understood": "something was asked", "wants": list(w)}


def done(**per): return per


def test_a_quest_line_says_heard_and_keeps_no_quote_marks_around_our_own_words(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    assert q.line(q.quests[0]) == "Q0 [active] Leave the lab. (given at start)"
    q.apply_wants(wants(want("go north to the road", "go north")), ev(("Go north to the road.",)), s)
    assert q.line(q.quests[-1]) == "Q1 [active] go north (heard: go north to the road)"
    assert '"' not in q.line(q.quests[-1])


def test_a_goal_that_names_nothing_to_do_starts_no_quest(tmp_path):
    assert qs(tmp_path, goal="").quests == []
    assert [q["id"] for q in qs(tmp_path, goal="Leave the lab.").quests] == ["Q0"]


def test_a_want_from_outside_the_text_is_rejected_and_one_that_repeats_a_quest_adds_evidence(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    added, evidence, rejected = q.apply_wants(wants(want("buy a potion"), want("choose one of them!")), ev(), s)
    assert added == ["Q1"] and evidence == [] and [r["why"] for r in rejected] == ["not in what the game said"]
    added, evidence, _ = q.apply_wants(wants(want("choose one!")), ev(("OAK: choose one of them!",)), s)
    assert added == [] and evidence == ["Q1"] and len(q.quests) == 2  # the newer quote is the newest evidence
    assert q.quests[-1]["words"] == "choose one!" and q.quests[-1]["step"] == s.step


def test_a_want_that_is_the_players_own_action_is_rejected_but_a_vocative_one_passes(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    s.name = "RED"
    _, _, rejected, = q.apply_wants(wants(want("RED turned on the PC.")), ev(("RED turned on the PC.",)), s)
    assert [r["why"] for r in rejected] == ["the player's own action"]
    assert q.apply_wants(wants(want("RED, raise your young monster by making it fight!")), ev(("RED, raise your young monster by making it fight!",)), s)[0] == ["Q1"]


def test_done_closes_on_the_quote_it_shows_in_the_text_or_the_arrival_name_and_on_nothing_else(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    assert q.apply_done(done(Q0={"happened": True, "quote": "told at start"}), ev(("You got it!",)), s) == []
    assert q.apply_done(done(Q0={"happened": True, "quote": "you got it"}), ev(("You got it!",)), s) == ["Q0"]
    assert q.quests[0]["status"] == "done"
    other = qs(tmp_path / "b")
    assert other.apply_done(done(Q0={"happened": True, "quote": "put back where you started"}),
                            ev((), then="put back where you started", refused=["walk south"]), sensed(tmp_path / "b")) == []
    assert other.apply_done(done(Q0={"happened": False, "quote": "OAK'S LAB"}), ev((), arrived="a1"), sensed(tmp_path / "b")) == []


def test_an_arrival_closes_a_quest_whose_quote_differs_only_in_punctuation(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    s.map.areas[s.map.area].name = "OAK'S LAB"
    assert q.apply_done(done(Q0={"happened": True, "quote": "OAKS LAB"}), ev((), arrived=s.map.area), s) == ["Q0"]


def test_focus_is_the_active_quest_with_the_newest_evidence_and_a_tie_goes_to_the_newest_quest(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    q.apply_wants(wants(want("go north to the road", "go north")), ev(("Go north to the road.",)), s)
    assert q.focus()["id"] == "Q1" and q.focus_line().startswith("Q1 [active] go north")
    s.step = 5
    q.apply_wants(wants(want("wait here", "wait")), ev(("Wait here.",)), s)
    assert q.focus()["id"] == "Q2" and q.others_line() == "Other quests: Leave the lab. (Q0); go north (Q1)"
    s.step = 9
    q.apply_wants(wants(want("go north to the road", "go north")), ev(("Go north to the road.",)), s)
    assert q.focus()["id"] == "Q1" and q.quests[-1]["status"] == "active"  # the newest evidence wins, wherever the quest was born
    s.step = 9
    q.apply_wants(wants(want("wait here", "wait")), ev(("Wait here.",)), s)
    assert q.focus()["id"] == "Q2"  # the same step: the quest that was added last is the newest


def test_a_record_opened_by_facing_gives_its_quest_the_option_at_the_faced_cell(tmp_path):
    s, q = sensed(tmp_path), qs(tmp_path)
    box = card.Option(1, "thing", "check the box, 2 steps east (not checked yet)", card.Dest("thing", s.map.area, (2, 0)), "measured")
    held = want("shut tight", "open it")
    record = {"text": "The box is shut tight.", "opened_by": "facing", "faced": "thing", "speaker": "", "area": s.map.area, "pos": [0, 0], "faced_cell": [2, 0]}
    q.apply_wants(wants(held), {"said": [record], "then": "moved on"}, s, [box])
    assert q.quests[-1]["target"] == card.okey(box.kind, box.target, s) != ""
    s.goal_key = q.goal_key()
    assert q.goal_key() == q.quests[-1]["target"]


def test_a_speaker_record_gives_the_option_where_that_record_was_last_seen(tmp_path):
    s, q = sensed(tmp_path), qs(tmp_path)
    box = card.Option(1, "thing", "check the person, 3 steps east", card.Dest("thing", s.map.area, (3, 0)), "measured")
    s.records = SimpleNamespace(by_name=lambda n: SimpleNamespace(spot=[s.map.area, 3, 0], where_of=lambda: (s.map.area, (3, 0))))
    record = {"text": "MOM: PROF.OAK is looking for you.", "opened_by": "walking", "faced": "", "speaker": "MOM", "area": s.map.area,
              "pos": [0, 0], "faced_cell": []}  # a text that came up on its own, from the person the records know as MOM
    q.apply_wants(wants(want("is looking for you", "find PROF.OAK")), {"said": [record], "then": "moved on"}, s, [box])
    assert q.quests[-1]["target"] == card.okey(box.kind, box.target, s)


def test_a_want_no_record_points_at_stores_no_target(tmp_path):
    s, q = sensed(tmp_path), qs(tmp_path)
    box = card.Option(1, "thing", "check the box", card.Dest("thing", s.map.area, (2, 0)), "measured")
    q.apply_wants(wants(want("choose one of them!")), ev(), s, [box])
    assert q.quests[-1]["target"] == "" and q.goal_key() == ""


def test_the_packet_says_who_the_player_is_what_was_said_and_the_quests_and_nothing_else(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    packet = q.packet(s, ev())
    assert packet.startswith("You are the player.\nThe game said:\n- [OAK] \"OAK: choose one of them!\"\nYour quests:\n- Q0 [active] Leave the lab. (given at start)")
    assert "Known here" not in packet and "Options:" not in packet and "You did:" not in packet
    s.name = "RED"
    assert q.packet(s, {"said": [], "arrived": "a1"}).startswith("You are RED.\nThe game said: nothing new\nArrived: ")


def test_the_packet_lists_the_five_active_quests_with_the_newest_evidence_first(tmp_path):
    q, s = qs(tmp_path), sensed(tmp_path)
    q.quests += [{"id": f"Q{i}", "objective": f"goal {i}", "words": f"words {i}", "status": "active", "step": i} for i in range(1, 7)]
    packet = q.packet(s, ev())
    assert [l for l in packet.splitlines() if l.startswith("- Q")] == [f"- Q{i} [active] goal {i} (heard: words {i})" for i in (6, 5, 4, 3, 2)]
