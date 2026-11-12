"""Only player/corpus.py may read RAM or import the old agent's world and loop."""
import re
from pathlib import Path

PLAYER = Path(__file__).resolve().parents[2] / "player"
BANNED = re.compile(r"\.ram\(|\.memory\[|truth_pokered|(?:from|import)\s+agent\.(?:world|loop)\b|from agent import (?:world|loop)")


def test_player_reads_ram_only_in_the_corpus_reader():
    for path in PLAYER.glob("*.py"):
        if path.name != "corpus.py": assert not BANNED.search(path.read_text(encoding="utf-8")), path.name
