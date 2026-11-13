"""Only player/corpus.py and the scoring code of player/watch.py may read RAM or import the old agent's world and loop."""
import re
from pathlib import Path

PLAYER = Path(__file__).resolve().parents[2] / "player"
BANNED = re.compile(r"\.ram\(|\.memory\[|truth_pokered")


def test_player_reads_ram_only_in_the_corpus_reader_and_the_watch_score():
    for path in PLAYER.glob("*.py"):
        if path.name not in ("corpus.py", "watch.py"): assert not BANNED.search(path.read_text(encoding="utf-8")), path.name
