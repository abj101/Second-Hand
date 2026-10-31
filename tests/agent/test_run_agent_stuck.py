"""The runner's evaluator-only softlock guard stops on a vanished, motionless player and nothing else."""
from scripts.run_agent import STUCK_STEPS, stuck_player

PLAYER = {"slot": 0, "picture": 1, "y": 60, "x": 64}


def row(sprites=(), x=5, y=5, battle=0):
    return {"map": 40, "x": x, "y": y, "battle": battle, "sprites": list(sprites)}


def run(rows):
    state, stops = {}, []
    for r in rows:
        state, stop = stuck_player(state, r)
        stops.append(stop)
    return stops


def test_hidden_motionless_player_stops_after_limit():
    stops = run([row([PLAYER])] + [row()] * STUCK_STEPS)
    assert stops == [False] * STUCK_STEPS + [True]


def test_intro_without_player_sprite_never_stops():
    assert not any(run([row()] * (STUCK_STEPS * 3)))


def test_battle_movement_and_reappearing_sprite_reset_the_count():
    hidden = [row()] * (STUCK_STEPS - 1)
    rows = [row([PLAYER]), *hidden, row([PLAYER]), *hidden, row(x=6), *hidden, row(battle=1), *hidden]
    assert not any(run(rows))
