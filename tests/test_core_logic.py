import random

from ripper.core.inputcheck import InputCheck
from ripper.core.playqueue import PlayQueue, QueueItem
from ripper.core.settings import Settings


def items(n):
    return [QueueItem(f"{i}.flac", str(i)) for i in range(n)]


def test_queue_order_repeat_and_editing():
    q = PlayQueue()
    q.replace(items(3))
    q.add_next(QueueItem("n", "next"))
    assert [q.advance().title, q.advance().title, q.advance().title] == ["next", "1", "2"]
    assert q.advance() is None
    q.repeat = "all"
    assert q.advance().title == "0"
    q.repeat = "one"
    assert q.advance(finished=True).title == "0"
    assert q.advance().title == "next"  # a manual skip still moves on
    q.move(q.index, 3)
    assert q.current.title == "next" and q.index == 3
    q.remove(0)
    assert q.current.title == "next" and q.index == 2


def test_shuffle_plays_everything_once_and_can_go_back():
    q = PlayQueue(random.Random(3))
    q.shuffle = True
    q.replace(items(6))
    heard = [q.current.title]
    while item := q.advance():
        heard.append(item.title)
    assert sorted(heard) == [str(i) for i in range(6)]
    assert q.previous().title == heard[-2]


def test_input_warnings():
    check = InputCheck(window=3)
    quiet = ([0.0, 0.0], [0.0, 0.0], [False, False])
    assert [check.add(*quiet) for _ in range(3)][-1] == ["No signal on the input."]
    check.reset()
    for _ in range(3):
        warnings = check.add([0.5, 0.1], [0.3, 0.05], [False, False])
    assert "differ by 16 dB" in warnings[0]
    assert "Clipping" in check.add([1.0, 0.9], [0.5, 0.5], [True, False])[0]


def test_settings_roundtrip_ignores_unknown_and_damaged_files(tmp_path):
    path = tmp_path / "s.json"
    Settings(samplerate=96000).save(path)
    assert Settings.load(path).samplerate == 96000
    path.write_text('{"samplerate": 48000, "future": 1}')
    assert Settings.load(path).samplerate == 48000
    path.write_text("not json")
    assert Settings.load(path).samplerate == 44100
