import subprocess, sys

if sys.platform == "win32" and not hasattr(subprocess.Popen, "_no_window"):
    # A parent with no console (an IDE's background task) gives every console child its own focus-stealing window; hide them all.
    _popen_init = subprocess.Popen.__init__
    def _hidden(self, *args, creationflags=0, **kwargs):
        _popen_init(self, *args, creationflags=creationflags | subprocess.CREATE_NO_WINDOW, **kwargs)
    subprocess.Popen.__init__, subprocess.Popen._no_window = _hidden, True
