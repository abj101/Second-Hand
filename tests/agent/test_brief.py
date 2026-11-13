from agent.brief import load_brief


def test_pokemon_brief_size():
    assert len(load_brief("pokemon_red").encode()) <= 8192
