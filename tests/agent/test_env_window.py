from types import SimpleNamespace

import pytest
from PIL import Image

from agent.observer import wait_settled
from agent.env_window import KEYS, SIZE, VK, WindowEnv, grabber, parse_crop, parse_keys
from player import run
from tests.agent.fakes import GridEnv


def window(frame, *, border=0, crop=None, keys=None):
    """A WindowEnv over a fake window whose client area shows `frame` scaled 3x inside `border` black pixels."""
    w, h = frame.width * 3 + 2 * border, frame.height * 3 + 2 * border
    client = Image.new("RGB", (w, h)); client.paste(frame.resize((frame.width * 3, frame.height * 3), Image.NEAREST), (border, border))
    log = []
    grab = lambda: (log.append(("grab",)), client.copy())[1]
    env = WindowEnv("fake", keys=keys, crop=crop, fps=10_000, grab=grab, send=lambda vk, up: log.append(("up" if up else "down", vk)),
                    focus=lambda: log.append(("focus",)))
    return env, log


def test_a_3x_window_reads_back_as_the_exact_160x144_game_screen():
    frame = GridEnv().screenshot()
    env, _ = window(frame)
    assert env.screenshot().size == SIZE and env.screenshot().tobytes() == frame.tobytes()


def test_the_crop_cuts_the_emulators_border_off_before_scaling():
    frame = GridEnv().screenshot()
    env, _ = window(frame, border=12, crop=parse_crop("12,12,480,432"))
    assert env.screenshot().tobytes() == frame.tobytes()
    assert window(frame, border=12)[0].screenshot().tobytes() != frame.tobytes()  # without the crop the border squeezes the picture


def test_a_press_focuses_holds_the_mapped_key_for_its_frames_and_feeds_every_frame_to_listeners():
    env, log = window(GridEnv().screenshot(), keys=parse_keys("A=s"))
    seen = []; env.listen(lambda image, seq: seen.append((image.size, seq)))
    env.press("A", 3)
    keys = [e for e in log if e[0] != "grab"]
    assert keys == [("focus",), ("down", VK["s"]), ("up", VK["s"])]
    assert log.index(("up", VK["s"])) == 1 + 1 + 3  # focus, down, 3 held frames, then up; 8 more frames after release
    assert seen == [(SIZE, n) for n in range(1, 12)]


def test_the_key_comes_back_up_even_when_a_frame_listener_fails():
    env, log = window(GridEnv().screenshot())
    env.listen(lambda image, seq: 1 / 0)
    with pytest.raises(ZeroDivisionError): env.press("RIGHT")
    assert log[-1] == ("up", VK[KEYS["RIGHT"]])


def test_a_screen_that_never_goes_still_stops_the_settle_wait_at_the_window_cap():
    shade = [0]
    def grab(): shade[0] += 1; return Image.new("RGB", SIZE, (shade[0] % 200 + 30, 40, 40))
    env = WindowEnv("fake", fps=10_000, grab=grab, send=lambda vk, up: None, focus=lambda: None)
    settle = wait_settled(env)
    assert not settle.settled and settle.waited == env.settle_frames


def test_key_map_overrides_named_buttons_and_rejects_unknown_ones():
    keys = parse_keys("a=A, start=space")
    assert keys["A"] == "a" and keys["START"] == "space" and keys["B"] == KEYS["B"]
    for bad in ("X=a", "A=f13", "A"):
        with pytest.raises(ValueError): parse_keys(bad)
    with pytest.raises(ValueError): WindowEnv("fake", grab=1, send=1, focus=1).press("TURBO")


def test_main_plays_the_named_window_with_its_key_map_and_refuses_a_save_state(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("_boot", lambda env: seen.append("boot")),
                        ("WindowEnv", lambda title, **k: SimpleNamespace(title=title, close=lambda: None, **k)), ("PyBoyEnv", lambda *a, **k: 1 / 0),
                        ("play", lambda env, *a, **k: seen.append((env.title, env.keys["B"], env.crop, env.input, env.mute)) or {})):
        monkeypatch.setattr(run, name, value)
    assert run.main(["--window", "mGBA", "--keys", "B=a", "--crop", "0,20,480,432", "--run", "w", "--decisions", "1"]) == 0
    assert seen == [("mGBA", "a", (0, 20, 480, 452), "post", False)]
    run.main(["--window", "Game", "--input", "focus", "--mute", "--run", "w", "--decisions", "1"])
    assert seen[-1] == ("Game", "z", None, "focus", True)
    with pytest.raises(SystemExit): run.main(["--window", "mGBA", "--state", "x.state", "--run", "w"])
    with pytest.raises(SystemExit): run.main(["--run", "w"])
    assert "--window" in capsys.readouterr().err


def test_mute_waits_for_the_games_sound_then_mutes_it_once_and_gives_it_back_on_close():
    calls, sessions = [], [0, 1]  # no audio session at start; the game opens one before the first press
    muter = lambda on: (calls.append(on), sessions.pop(0) if on and sessions else 1)[1]
    env = WindowEnv("fake", fps=10_000, mute=True, muter=muter, grab=lambda: Image.new("RGB", SIZE), send=lambda vk, up: None, focus=lambda: None)
    env.press("A", 1); env.press("A", 1)
    env.close()
    assert calls == [True, True, False]


def test_without_mute_the_games_sound_is_never_touched():
    calls = []
    env = WindowEnv("fake", fps=10_000, muter=calls.append, grab=lambda: Image.new("RGB", SIZE), send=lambda vk, up: None, focus=lambda: None)
    env.press("A", 1); env.close()
    assert calls == []


def test_watch_streams_the_window_between_presses_and_stops_at_close():
    import threading, time
    seen, enough = [], threading.Event()
    env = WindowEnv("fake", fps=1000, grab=lambda: Image.new("RGB", SIZE), send=lambda vk, up: None, focus=lambda: None)
    env.watch(lambda image, seq: (seen.append((image.size, seq)), len(seen) >= 5 and enough.set()))
    assert enough.wait(5)  # frames arrive with no press or tick from the agent
    env.close(); time.sleep(0.05); n = len(seen); time.sleep(0.05)
    assert len(seen) == n and seen[:5] == [(SIZE, k) for k in range(1, 6)]


def test_capture_takes_the_fast_path_only_after_it_matched_the_full_render_on_a_real_frame():
    blank, game = Image.new("RGB", SIZE), GridEnv().screenshot()
    calls, frames = [], [blank, game]
    def grab(fast):
        calls.append(fast); full = frames[0]
        return full if not fast else full.copy()
    grab_one = grabber(grab)
    assert grab_one() == blank and calls == [False]  # a flat frame proves nothing: no fast try
    frames.pop(0); grab_one(); grab_one()
    assert calls == [False, False, True, True]  # matched on the real frame, then fast only


def test_a_window_the_fast_copy_sees_black_stays_on_the_full_render():
    game, calls = GridEnv().screenshot(), []
    grab_one = grabber(lambda fast: (calls.append(fast), Image.new("RGB", SIZE) if fast else game)[1], tries=3)
    for _ in range(5): assert grab_one() == game
    assert calls == [False, True] * 3 + [False, False]
