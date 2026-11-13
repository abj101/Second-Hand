import numpy as np
from PIL import Image
from agent.track import Odometer

W, H = 160, 144
RNG = np.random.default_rng(1)
def blocks(h, w, n): return np.kron(RNG.integers(0, 255, (h // n, w // n, 3), dtype=np.uint8), np.ones((n, n, 1), np.uint8))  # tile-like flat blocks
BG, SPRITE = blocks(H, 400, 8), blocks(16, 16, 4)

def frame(cam, sprite=None, static=None):
    world = BG.copy()
    for pos, tex in ((sprite, SPRITE), (static, SPRITE[::-1])):
        if pos: world[pos[1]:pos[1] + 16, pos[0]:pos[0] + 16] = tex
    return Image.fromarray(world[:, cam:cam + W])

def test_odometer_sums_camera_scroll_at_1_2_and_4_pixels_per_frame():
    from agent.track import Odometer
    for step in (1, 2, 4):
        odo = Odometer(); odo(frame(0), 0)
        for seq in range(1, 9): odo(frame(seq * step), seq)
        moves = odo.take()[0]["moves"]
        assert sum(move[1] for move in moves) == -8 * step and all(move[2] == 0 for move in moves)


def test_odometer_ignores_static_hud_and_sliding_dialogue_band():
    from PIL import ImageDraw
    from agent.track import Odometer
    base = frame(0); hud = base.copy(); ImageDraw.Draw(hud).rectangle((0, 0, W, 15), fill="white")
    box = hud.copy(); ImageDraw.Draw(box).rectangle((0, 110, W, 143), fill="black")
    text = box.copy(); ImageDraw.Draw(text).text((8, 116), "A short message", fill="white")
    odo = Odometer(); odo(base, 0); odo(hud, 1); odo(box, 2); odo(text, 3)
    seg = odo.take()[0]
    assert seg["moves"] == [] and seg["cut"] is None and seg["uncertain"] == 3


def test_odometer_splits_fade_and_keeps_destination_arrival():
    from PIL import Image
    from agent.track import Odometer
    odo = Odometer(); odo(frame(0), 0)
    for seq in range(1, 4): odo(frame(seq), seq)
    odo(Image.new("RGB", (W, H), "black"), 4)
    odo(frame(100), 5)
    for seq in range(6, 9): odo(frame(100 + seq - 5), seq)
    first, second = odo.take()
    assert first["cut"] == "blank" and sum(move[1] for move in first["moves"]) == -3
    assert second["arrival"].tobytes() == frame(100).tobytes() and sum(move[1] for move in second["moves"]) == -3


def test_odometer_marks_instant_cut_without_blank():
    from PIL import Image
    from agent.track import Odometer
    odo = Odometer(); odo(frame(0), 0); destination = Image.fromarray(blocks(H, W, 8)); odo(destination, 1)
    first, second = odo.take()
    assert first["cut"] == "jump" and second["arrival"].tobytes() == destination.tobytes()


def test_odometer_counts_ambiguous_text_frame_without_motion():
    from PIL import ImageDraw
    from agent.track import Odometer
    base = frame(0); text = base.copy(); ImageDraw.Draw(text).rectangle((0, 120, W, 143), fill="white")
    odo = Odometer(); odo(base, 0); odo(text, 1); seg = odo.take()[0]
    assert not seg["moves"] and seg["uncertain"] == 1 and seg["cut"] is None


def test_odometer_discontinuity_closes_a_gap_segment():
    from agent.track import Odometer
    odo = Odometer(); odo(frame(0), 0); odo(None, 1); seg = odo.take()[0]
    assert seg["gap"] and seg["frames"] == 1


def test_odometer_take_through_leaves_later_frames_for_next_drain():
    from agent.track import Odometer
    odo = Odometer(); odo(frame(0), 0)
    for seq in range(1, 4): odo(frame(seq), seq)
    first = odo.take(through=2); second = odo.take()
    assert [m[0] for s in first for m in s["moves"]] == [1, 2]
    assert [m[0] for s in second for m in s["moves"]] == [3]


def test_odometer_concurrent_take_does_not_lose_10000_frames():
    from threading import Event, Thread
    from agent.track import Odometer
    odo, done, counts, sums = Odometer(), Event(), [], []
    image = frame(0)
    def write():
        for seq in range(10000): odo(image, seq)
        done.set()
    def read():
        while not done.wait(0.001):  # yield the GIL so the writer runs; a bare spin starved it for ~300s
            batches = odo.take(); counts.extend(s["frames"] for s in batches); sums.extend(m[1] for s in batches for m in s["moves"])
        batches = odo.take(); counts.extend(s["frames"] for s in batches); sums.extend(m[1] for s in batches for m in s["moves"])
    writer = Thread(target=write); reader = Thread(target=read); writer.start(); reader.start(); writer.join(); reader.join()
    assert sum(counts) == 10000 and sum(sums) == 0


def test_odometer_waits_through_repeated_blank_frames():
    from PIL import Image
    from agent.track import Odometer
    black = Image.new("RGB", (W, H), "black"); odo = Odometer(); odo(frame(0), 0)
    odo(black, 1); odo(black, 2); odo(frame(50), 3)
    segments = odo.take()
    assert len([s for s in segments if s["cut"] == "blank"]) == 1
    assert segments[-1]["arrival"].tobytes() == frame(50).tobytes()


def test_odometer_records_forced_one_tile_shift_without_held_key():
    odo = Odometer(16); odo(frame(0), 0); odo(frame(16), 1)
    [move] = odo.take()[0]["moves"]
    assert move[0] == 1 and abs(move[1]) == 16 and move[2] == 0 and move[3] is None


def test_odometer_verdict_uses_sequence_coverage_and_rejects_gaps_and_arrivals():
    odo = Odometer(16); still = frame(0); odo(still, 0); odo(still, 1)
    assert odo.verdict(1) == (0, 0)
    odo(None, 2); assert odo.verdict(2) is None
    odo(still, 3); assert odo.verdict(3) is None
    odo.reset(); assert odo.verdict(1) is None


def test_odometer_terminal_blank_is_not_a_camera_still_verdict():
    odo = Odometer(16); odo(frame(0), 0); odo(Image.new("RGB", (W, H), "black"), 1)
    assert odo.verdict(1) is None
