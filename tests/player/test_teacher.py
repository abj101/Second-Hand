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
        reply({"kinds": ["floor"]}),
        reply({"text": "HELLO\nWORLD"}),
        reply({"layout": "dialogue"}),
        reply({"agree": False, "wrong": "the door is north"}),
    ])

    looks = teacher.label_looks(model, {"t1": Image.new("RGB", (16, 16))})
    text = teacher.read_text(model, frame)
    layout = teacher.label_layout(model, frame)
    verdict = teacher.check(model, frame, "a door to the north")

    assert looks == {"t1": "floor"}
    assert text == "HELLO\nWORLD"
    assert layout == "dialogue"
    assert verdict == {"agree": False, "wrong": "the door is north"}
    assert model.calls == 4
    assert [kwargs["role"] for _, kwargs in model.seen] == ["label_looks", "read_text", "label_layout", "check"]


def test_label_looks_sends_one_upscaled_image_and_maps_kinds_to_ids():
    red, blue, green = (Image.new("RGB", (16, 16), c) for c in ("red", "blue", "green"))
    model = RecordingModel([reply({"kinds": ["wall", "door"]})])  # shorter than the tile list

    looks = teacher.label_looks(model, {"a": red, "b": blue, "c": green})

    assert looks == {"a": "wall", "b": "door"}
    assert model.calls == 1
    (system, user, images, schema), kwargs = model.seen[0]
    assert len(images) == 1
    sheet = images[0]
    assert sheet.size == (3 * 72, 84)  # three tiles in one row, each 64 px after the 4x upscale
    assert sheet.getpixel((72 + 4 + 60, 12 + 60)) == (0, 0, 255)  # the second tile's far corner is blue
    assert schema["properties"]["kinds"]["items"]["enum"] == list(teacher.KINDS)
    assert kwargs["role"] == "label_looks"


def test_a_malformed_reply_gives_an_empty_answer_not_an_error():
    frame = Image.new("RGB", (160, 144))
    model = RecordingModel([
        reply(None),
        reply({"kinds": "wall"}),
        reply(None),
        reply({"text": 3}),
        reply({"layout": "cave"}),
        reply({"agree": "yes"}),
    ])

    assert teacher.label_looks(model, {"t": Image.new("RGB", (16, 16))}) == {}
    assert teacher.label_looks(model, {"t": Image.new("RGB", (16, 16))}) == {}
    assert teacher.read_text(model, frame) == ""
    assert teacher.read_text(model, frame) == ""
    assert teacher.label_layout(model, frame) == "other"
    assert teacher.check(model, frame, "card") == {"agree": True, "wrong": ""}
