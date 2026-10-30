import subprocess, sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
CHILD = "import ctypes; h = ctypes.windll.kernel32.GetConsoleWindow(); print(int(bool(h and ctypes.windll.user32.IsWindowVisible(h))))"
PARENT = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import agent, subprocess; print(subprocess.run([sys.executable, '-c', {CHILD!r}], capture_output=True, text=True).stdout.strip())"


@pytest.mark.skipif(sys.platform != "win32", reason="console windows are a Windows concept")
def test_child_of_a_console_less_parent_gets_no_visible_window():
    # DETACHED_PROCESS gives the parent no console, as an IDE's background task does; without agent's default the child would open a window.
    done = subprocess.run([sys.executable, "-c", PARENT], capture_output=True, text=True, timeout=20,
                          creationflags=subprocess.DETACHED_PROCESS)
    assert done.stdout.strip() == "0", done.stderr
