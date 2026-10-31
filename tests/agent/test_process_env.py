"""The emulator runs in its own process; frames cross through a shared-memory ring and keep the live facade's contract."""
import threading
import pytest
import agent.env_pyboy as env_module
from agent.env_pyboy import _FRAME, _HEAD, _SLOTS, _SLOT, _read_slot, _write_slot


def test_ring_slot_round_trips_and_reports_overwritten_frames():
    buf = bytearray(_HEAD.size + _SLOTS * (_SLOT.size + _FRAME))
    first, second = bytes([1]) * _FRAME, bytes([2]) * _FRAME
    _write_slot(buf, 5, 0, 1.5, True, first)
    assert _read_slot(buf, 5, 0) == (first, 1.5, True)
    assert _HEAD.unpack_from(buf, 0) == (5, 0, 0)
    _write_slot(buf, 5 + _SLOTS, 0, 2.0, False, second)  # same slot, a full ring later
    assert _read_slot(buf, 5, 0) is None
    assert _read_slot(buf, 5 + _SLOTS, 1) is None  # another generation's frame is never returned


def test_process_host_runs_real_rom_out_of_process_and_keeps_the_facade():
    # ~3 s: spawning the emulator process and booting PyBoy is the work under test.
    try: rom = env_module.find_rom()
    except FileNotFoundError: pytest.skip("No Pokémon Red ROM found")
    host = env_module.ProcessPyBoyHost(rom)
    env, result, published = host.env, [], []
    def agent():
        try:
            start = env.snapshot()
            env.tick(10)
            pressed = []; env.press("A", 4, on_frame=pressed.append)
            batch = env.frames_after(start)
            ram = env.read_ram((0xD35E,))
            saved = env.save_snapshot()
            result.append((start, pressed, batch, ram, saved))
        except BaseException as error: result.append(error)
        finally: host.stop()
    worker = threading.Thread(target=agent); worker.start()
    host.run(published.append)
    worker.join(10)
    start, pressed, batch, ram, saved = result[0]
    assert host._proc.pid != threading.get_native_id() and not host._proc.is_alive()
    assert start.image.size == (160, 144) and len(pressed) == 12  # 4 held + 8 released frames
    assert batch.frames and all(f.frame_seq > start.frame_seq for f in batch.frames)
    assert 0xD35E in ram.values and saved.state and published
    with pytest.raises(env_module.LiveEnvClosed): env.snapshot()
