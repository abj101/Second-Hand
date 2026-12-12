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


