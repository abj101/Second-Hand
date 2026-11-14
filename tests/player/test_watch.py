from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from player import act, card, run, senses, watch
from player.letters import Letters
from player.watch import Reading, Watchers
from tests.agent.fakes import StubModel
from tests.player.screens import Script, glyph_rows, letters as table, sensed, view

FIX = Path(__file__).parent / "fixtures"
MAIN, MOVES = (Image.open(FIX / n).convert("RGB") for n in ("battle_main.png", "battle_moves.png"))
ENEMY_BAR, OWN_BAR = (32, 18, 80, 22), (96, 74, 144, 78)  # in battle_main.png: both full (48 px)


def reply(**data): return SimpleNamespace(data=data, ms=1.0, text="")


def battle(tmp_path):
    """A Sensed on the real main-battle-menu fixture whose letter table reads the digits '20/ 20' under the own bar (row 10, glyph columns 12-17)."""
    g, t = senses.glyphs(MAIN), Letters()
    for glyph, ch in ((g[5][10], " "), (g[10][12], "2"), (g[10][13], "0"), (g[10][14], "/"), (g[10][16], "2"), (g[10][17], "0")):
        for _ in range(2): t.vote(glyph, ch, source="game", step=0)
    s = sensed(tmp_path, view(layout="L1", glyphs=g)); s.letters, s.frame = t, MAIN
    return s


def test_bars_finds_both_hp_bars_and_their_fill_and_reads_a_partial_bar():
    found = dict(watch.bars(MAIN))
    assert found[ENEMY_BAR] == 1.0 and found[OWN_BAR] == 1.0
    bar = Image.new("RGB", (160, 144), "white")
    for x in range(20, 68):
        for y in (10, 13): bar.putpixel((x, y), (0, 0, 0))
    for y in (11, 12):
        for x in [19, 68, *range(20, 47)]: bar.putpixel((x, y), (0, 0, 0))  # 27 of 48 filled
    assert watch.bars(bar) == [((20, 10, 68, 14), 27 / 48)]


def test_digits_are_read_from_a_letters_reading_as_a_number_candidate(tmp_path):
    s = battle(tmp_path)
    assert {"kind": "number", "where": (10, 12, 18), "text": "20/ 20"} in watch.candidates(s)


def test_a_named_readout_is_read_on_the_next_frame_of_its_layout_with_no_model_call(tmp_path):
    s, w = battle(tmp_path), Watchers(tmp_path, "t")
    cands = watch.candidates(s)
    pick = lambda kind, where: next(i for i, c in enumerate(cands, 1) if c["kind"] == kind and c["where"] == where)
    model = StubModel([reply(layout="battle", items=[{"n": pick("bar", ENEMY_BAR), "owner": "enemy", "label": "health"}, {"n": pick("bar", OWN_BAR), "owner": "you", "label": "health"},
                                                    {"n": pick("number", (10, 12, 18)), "owner": "you", "label": "health"}]), reply(n=2)])
    w.see(s, model)
    assert model.calls == 2 and s.layouts["L1"] == "battle"  # the naming call, then the two-way owner question
    assert watch.health(s.readings, "you") == 1.0 and watch.health(s.readings, "enemy") == 1.0
    assert s.status == "You: health 20/20, health 100%; enemy health 100%"
    for _ in range(3): w.see(s, model)
    assert model.calls == 2  # the names stand: the later frames of the layout cost nothing
    rows = [__import__("json").loads(l) for l in (tmp_path / "watchers.jsonl").read_text().splitlines()]
    assert {(r["kind"], r["owner"], r["label"], r["source"]) for r in rows} >= {("bar", "you", "health", "guess"), ("number", "you", "health", "guess")}


def test_a_watcher_that_cannot_be_read_on_three_frames_in_a_row_is_dropped_and_logged(tmp_path):
    s, w = battle(tmp_path), Watchers(tmp_path, "t")
    w.named["L1"] = [{"kind": "bar", "where": ENEMY_BAR, "owner": "enemy", "label": "health", "miss": 0}]
    s.layouts["L1"] = "battle"; s.frame = Image.new("RGB", (160, 144), "white")  # the bar is gone
    assert [w.read(s) for _ in range(2)] == [[], []] and not w.named["L1"][0].get("dropped")
    w.read(s)
    assert w.named["L1"][0]["dropped"] and "unreadable" in (tmp_path / "watchers.jsonl").read_text()


def test_a_health_number_that_disagrees_with_its_bar_by_more_than_ten_percent_drops_both(tmp_path):
    s, w = battle(tmp_path), Watchers(tmp_path, "t")
    s.layouts["L1"] = "battle"
    bar = {"kind": "bar", "where": OWN_BAR, "owner": "you", "label": "health", "miss": 0}
    number = {"kind": "number", "where": (10, 12, 18), "owner": "you", "label": "health", "miss": 0}
    w.named["L1"] = [bar, number]
    assert len(w.read(s)) == 2  # 20/20 and a full bar agree
    s.frame = Image.new("RGB", (160, 144), "white"); s.frame.paste(MAIN.crop((95, 74, 145, 78)), (95, 74))
    for x in range(110, 144): s.frame.putpixel((x, 75), (255, 255, 255)); s.frame.putpixel((x, 76), (255, 255, 255))  # the bar now shows 14 of 48
    assert w.read(s) == [] and bar["dropped"] and number["dropped"]


def test_a_health_number_with_no_health_bar_in_its_panel_is_dropped(tmp_path):
    s, w = battle(tmp_path), Watchers(tmp_path, "t")
    number = {"kind": "number", "where": (10, 12, 18), "owner": "you", "label": "health", "miss": 0}
    w.named["L1"] = [number]
    assert w.read(s) == [] and number["dropped"]  # a PP counter named health sits in no bar's box


def test_the_card_keeps_the_status_line_under_the_cap(tmp_path):
    s = sensed(tmp_path); s.status = "You: health 20/20, health 100%; enemy SQUIRTLE health 100%; moves: SCRATCH -30%, GROWL"
    s.objectives = [{"id": "L1", "status": "open", "quote": "y" * 60}] * 3
    s.journal.entries[:] = [{"n": i, "step": i, "option": "o" * 160, "note": "n"} for i in range(1, 7)]
    text = card.card(s, card.options(s))
    assert len(text) <= card.CARD_CAP and s.status in text and text.splitlines()[2] == s.status  # the name, where, then the status


# ---- repeat until ----
MAIN_MENU = view(layout="main", glyphs=glyph_rows(r14="▶FIGHT  PKMN", r16=" ITEM   RUN"))
MOVE_MENU = view(layout="moves", glyphs=glyph_rows(r14="▶TACKLE", r16=" GROWL"))
TEXT = view(layout="box", glyphs=glyph_rows(r14="PIDGEY FAINTED"))


def rounds(tmp_path, monkeypatch, views, reads, option_text="TACKLE", labels=()):
    """repeat on a scripted battle: views[i] is the screen after i presses, reads[i] its readings (enemy and own health)."""
    s = sensed(tmp_path, MAIN_MENU, layouts={"main": "battle", "moves": "battle", "box": "dialogue", **dict(labels)}); s.step = 3
    env = Script(s, views).patch(monkeypatch)
    s.view = MAIN_MENU; s.watch = SimpleNamespace(read=lambda s: reads[min(env.at, len(reads) - 1)], log_move=lambda *a: logged.append(a))
    logged = []; s.readings = reads[0]
    wake = act.carry_out(env, s, card.Option(1, "repeat", "", {"row": 0, "col": 0, "text": option_text}, "game"))
    return s, env, wake, logged


def hp(enemy, own=1.0): return [Reading("bar", "enemy", "health", enemy), Reading("bar", "you", "health", own)]


def test_repeat_runs_rounds_until_the_battle_ends_and_logs_each_round(tmp_path, monkeypatch):
    # FIGHT, TACKLE, text, back at the main menu with the enemy lower, again, then the layout goes back to the world
    views = [MAIN_MENU, MOVE_MENU, TEXT, MAIN_MENU, MOVE_MENU, TEXT, view()]
    reads = [hp(1.0), hp(1.0), hp(1.0), hp(.6), hp(.6), hp(.6), hp(.0), []]
    s, env, wake, logged = rounds(tmp_path, monkeypatch, views, reads)
    assert wake.kind == "battle_end" and env.pressed.count("A") >= 4
    assert [(m, round(d, 1)) for _, m, _, d, _ in logged] == [("TACKLE", .4)]  # the first round's drop; the second ended with the battle


def test_repeat_does_not_stop_on_new_battle_text(tmp_path, monkeypatch):
    views = [MAIN_MENU, MOVE_MENU, TEXT, TEXT, MAIN_MENU, MOVE_MENU, TEXT, MAIN_MENU, MOVE_MENU, TEXT, MAIN_MENU]
    reads = [hp(1.0), hp(1.0), hp(.8), hp(.8), hp(.8), hp(.8), hp(.6), hp(.6), hp(.6), hp(.4), hp(.4)]
    s, env, wake, logged = rounds(tmp_path, monkeypatch, views, reads)
    assert len(logged) >= 2 and len(s.texts) >= 1 and wake.kind != "battle_end"  # texts were read and the rounds went on


def test_repeat_stops_on_a_choice_screen_that_is_neither_battle_menu(tmp_path, monkeypatch):
    other = view(layout="items", glyphs=glyph_rows(r14="▶POTION", r16=" CANCEL"))
    views = [MAIN_MENU, MOVE_MENU, TEXT, other, other]
    reads = [hp(1.0), hp(1.0), hp(.8), hp(.8), hp(.8)]
    s, env, wake, logged = rounds(tmp_path, monkeypatch, views, reads, labels=[("items", "menu")])
    assert len(logged) == 1 and "choice" in wake.detail


def test_repeat_stops_after_two_rounds_without_an_enemy_drop(tmp_path, monkeypatch):
    views = [MAIN_MENU, MOVE_MENU, TEXT] + [MAIN_MENU, MOVE_MENU, TEXT] * 6
    s, env, wake, logged = rounds(tmp_path, monkeypatch, views, [hp(1.0)])
    assert len(logged) == act.NO_EFFECT and "no_effect" in wake.detail


def test_own_health_below_a_quarter_wakes_the_decider_and_ends_the_repeat(tmp_path, monkeypatch):
    views = [MAIN_MENU, MOVE_MENU, TEXT, MAIN_MENU] * 3
    reads = [hp(1.0, .6), hp(1.0, .6), hp(.8, .2), hp(.8, .2)]
    s, env, wake, logged = rounds(tmp_path, monkeypatch, views, reads)
    assert wake.kind == "low_health" and len(logged) == 1


def test_the_card_offers_each_move_as_a_pick_and_as_a_repeat_on_a_move_menu(tmp_path):
    s = sensed(tmp_path, MOVE_MENU, layouts={"moves": "battle"}); s.watch = Watchers(tmp_path, "t"); s.watch.named["moves"] = [{"kind": "menu", "where": None, "owner": "none", "label": "move"}]
    texts = [o.text for o in card.options(s)]
    assert 'pick "TACKLE"' in texts and "use TACKLE until the battle ends or something new appears" in texts and "use GROWL until the battle ends or something new appears" in texts


def test_the_status_line_lists_moves_with_their_mean_enemy_drop_once_measured():
    menu = Reading("menu", "none", "move", ["TACKLE", "GROWL"])
    assert watch.status([menu], {"TACKLE": [.3, .4]}) == "moves: TACKLE -35%, GROWL"


# ---- score (offline, against RAM) ----
def test_digits_reads_the_own_hp_in_the_panel_of_the_bar(tmp_path):
    s = battle(tmp_path)
    assert watch.digits(s.letters, MAIN, OWN_BAR) == (20, 20) and watch.digits(s.letters, MAIN, ENEMY_BAR) is None  # the enemy panel shows no number


def test_score_compares_bars_and_digits_with_ram_and_calls_no_model(tmp_path, monkeypatch):
    import agent.env_pyboy, agent.observer, scripts.truth_pokered as truth
    env = SimpleNamespace(ram=lambda a: 0x63, load=lambda p: None, screenshot=lambda: MAIN, press=lambda *a: None, close=lambda: None)
    ram = {"battle": 1, "hp": 20, "max_hp": 20, "enemy_hp": 20, "enemy_max_hp": 20}
    monkeypatch.setattr(agent.env_pyboy, "PyBoyEnv", lambda: env); monkeypatch.setattr(agent.observer, "wait_settled", lambda e: None)
    monkeypatch.setattr(truth, "read", lambda e: dict(ram))
    res = watch.score(battle(tmp_path).letters, [("a", "x"), ("b", "y")], press=("A", "A"))
    assert res["frames"] == 6 and res["bar_found"] == 1.0 and res["bar_within_1px"] == 1.0 and res["digits"] == 1.0 and res["pass"] is False  # 6 frames: under the gate's 60
    ram.update(hp=10)  # RAM now says half health while the bar and the digits still show full
    res = watch.score(battle(tmp_path).letters, [("a", "x")], press=()); assert res["bar_within_1px"] == .5 and res["digits"] == 0.0


def test_place_names_the_screen_corner_of_a_candidate():
    assert watch.place({"kind": "bar", "where": ENEMY_BAR}) == "top left" and watch.place({"kind": "bar", "where": OWN_BAR}) == "bottom right"
    assert watch.place({"kind": "number", "where": (10, 12, 18)}) == "bottom right"


def test_a_swapped_naming_of_the_two_health_bars_is_corrected_by_the_two_way_question_and_the_number_follows_its_bar(tmp_path):
    s, w = battle(tmp_path), Watchers(tmp_path, "t")
    cands = watch.candidates(s); at = lambda kind, where: next(i for i, c in enumerate(cands, 1) if c["kind"] == kind and c["where"] == where)
    model = StubModel([reply(layout="battle", items=[{"n": at("bar", ENEMY_BAR), "owner": "you", "label": "health"}, {"n": at("bar", OWN_BAR), "owner": "enemy", "label": "health"},
                                                    {"n": at("number", (10, 12, 18)), "owner": "enemy", "label": "health"}]), reply(n=2)])
    w.see(s, model)
    assert watch.health(s.readings, "you") == 1.0 and [r.owner for r in s.readings if r.kind == "number"] == ["you"]
    assert {w_["owner"] for w_ in w.named["L1"] if w_["where"] == OWN_BAR} == {"you"}


def test_a_hollow_box_is_not_a_bar():
    box = Image.new("RGB", (160, 144), "white")
    for x in range(20, 100):
        for y in (40, 44): box.putpixel((x, y), (0, 0, 0))
    for y in range(41, 44):
        for x in (19, 100): box.putpixel((x, y), (0, 0, 0))
    assert watch.bars(box) == []
