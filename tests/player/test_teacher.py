from types import SimpleNamespace

from PIL import Image

from player import teacher
from tests.agent.fakes import StubModel


class RecordingModel(StubModel):
    """StubModel that also keeps the arguments of every ask."""
    def __init__(self, replies):
        super().__init__(replies); self.seen = []

    def ask(self, *args, **kwargs):
        self.seen.append((args, kwargs))
        return super().ask(*args, **kwargs)


def reply(data): return SimpleNamespace(data=data, text="")


def test_teacher_answers_are_plain_values_for_the_caller_to_store_as_guesses():
    frame = Image.new("RGB", (160, 144))
    model = RecordingModel([
        reply({"text": "HELLO\nWORLD"}),
        reply({"layout": "dialogue"}),
    ])

    text = teacher.read_text(model, frame)
    layout = teacher.label_layout(model, frame)

    assert text == "HELLO\nWORLD"
    assert layout == ("dialogue", {})
    assert model.calls == 2
    assert [kwargs["role"] for _, kwargs in model.seen] == ["read_text", "label_layout"]


def test_kinds_keeps_only_the_listed_cells_and_the_kinds_the_game_can_hold():
    model = RecordingModel([reply({"items": [{"cell": "3,4", "kind": "object"}, {"cell": "9,9", "kind": "person"}, {"cell": "5,5", "kind": "cake"}, {"cell": "6,6", "kind": "sign"}]})])
    assert teacher.kinds(model, Image.new("RGB", (160, 144)), ["3,4", "5,5", "6,6"]) == {"3,4": ("object", ""), "6,6": ("sign", "")}
    assert model.seen[0][1]["role"] == "kinds"
    assert teacher.kinds(RecordingModel([reply(None)]), Image.new("RGB", (160, 144)), ["3,4"]) == {}


def test_kinds_keeps_the_name_and_cuts_it_to_four_words():
    model = RecordingModel([reply({"items": [{"cell": "3,4", "kind": "object", "name": "poke ball on the table top"}, {"cell": "5,5", "kind": "sign", "name": "  "}]})])
    assert teacher.kinds(model, Image.new("RGB", (160, 144)), ["3,4", "5,5"]) == {"3,4": ("object", "poke ball on the"), "5,5": ("sign", "")}
    assert "at most 4 words" in model.seen[0][0][1]


def test_kinds_gives_an_empty_name_when_the_reply_has_none():
    model = RecordingModel([reply({"items": [{"cell": "3,4", "kind": "person"}]})])
    assert teacher.kinds(model, Image.new("RGB", (160, 144)), ["3,4"]) == {"3,4": ("person", "")}


def test_a_malformed_reply_gives_an_empty_answer_not_an_error():
    frame = Image.new("RGB", (160, 144))
    model = RecordingModel([
        reply(None),
        reply({"text": 3}),
        reply({"layout": "cave"}),
    ])

    assert teacher.read_text(model, frame) == ""
    assert teacher.read_text(model, frame) == ""
    assert teacher.label_layout(model, frame) == ("other", {})


def test_read_text_carries_the_200_token_cap_and_fill_blank_sends_no_image():
    model = RecordingModel([reply({"text": "HI"}), reply({"chars": ["A", "'s"]}), reply({"chars": ["A"]}), reply({"chars": ["AAA", "B"]})])
    teacher.read_text(model, Image.new("RGB", (160, 144)))
    assert model.seen[0][1]["max_tokens"] == 200 == teacher.READ_TOKENS
    assert teacher.fill_blank(model, "_ET_ GO", 2) == ["A", "'s"]
    args, kwargs = model.seen[1]
    assert kwargs["role"] == "fill_blank" and not (args[2] if len(args) > 2 else kwargs.get("images")) and "_ET_ GO" in args[1]
    assert teacher.fill_blank(model, "_ET_", 2) == []  # wrong count
    assert teacher.fill_blank(model, "_ET_", 2) == []  # an answer longer than 2 characters


def test_place_keeps_kind_and_look_cuts_the_look_to_twelve_words_and_an_unknown_kind_is_other():
    model = RecordingModel([reply({"kind": "indoors", "looks_like": "one two three four five six seven eight nine ten eleven twelve thirteen", "exits": [{"x": 3, "y": 4, "what": "stairs"}]}),
                            reply({"kind": "cave", "looks_like": ""})])
    got = teacher.place(model, Image.new("RGB", (480, 432)), "Pokémon Red")
    assert got == {"kind": "indoors", "looks_like": "one two three four five six seven eight nine ten eleven twelve"}  # ways out are not taken from the eyes
    assert model.seen[0][1]["role"] == "place" and model.seen[0][0][0].startswith("The game is Pokémon Red. You look at one Game Boy place.")
    capped = teacher.place(model, Image.new("RGB", (480, 432)))
    assert capped["kind"] == "other" and not model.seen[1][0][0].startswith("The game is")


def test_place_gives_none_when_there_is_no_dict_reply():
    assert teacher.place(RecordingModel([reply(None)]), Image.new("RGB", (480, 432))) is None
