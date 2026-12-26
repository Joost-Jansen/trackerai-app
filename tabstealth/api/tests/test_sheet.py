"""Sheets: a tab as text and back, what an edit leaves alone, the checks, and bar times in a video."""

import io

import guitarpro as gp
import pytest
from tabreader import gpfile, sheet

TEXT = """
title: Test
artist: Someone
tempo: 120
ring: yes

[Intro]
1: |: 8=6/3+3/0 8=5/1 4=4/0!- 4.=1/(3h)5h~^"Am7" 8=1/7
2: 8t=3/2s 8t=3/4 8t=3/x 4=2/3B 4=r 4=2/3t :|x3
time: 3/4
3: 2.=6/0*+1/0g%   ?hard to read, blurry
4: =3
"""


def again(song):
    return gpfile.load(gpfile.dump(song))


def test_text_to_guitar_pro_and_back():
    s = sheet.parse(TEXT)
    assert sheet.problems(s) == []
    back = sheet.read(again(sheet.build(s)), review=sheet.review(s))
    assert back == s
    assert sheet.parse(sheet.dump(back)) == s
    full = again(sheet.build(s)).tracks[0].measures[1].voices[0].beats[3].notes[0]
    assert max(p.value for p in full.effect.bend.points) == 4  # quarter tones, as Guitar Pro counts
    assert sheet.review(s) == [{"bar": 2, "reasons": ["hard to read", "blurry"]}]
    assert back.bars[1].plays == 3 and back.bars[2].time == (3, 4) and back.bars[0].section == "Intro"


def test_endings_and_tuning_survive_the_file():
    s = sheet.parse("tuning: 38 45 50 55 59 64\ncapo: 2\n1: |: 1=6/0\n2: alt=1 1=6/2 :|\n3: alt=2 1=6/3")
    back = sheet.read(again(sheet.build(s)))
    assert back == s and back.tuning[0] == 38 and [b.alt for b in back.bars] == [0, 1, 2]


def test_every_mistake_is_reported_at_once():
    with pytest.raises(sheet.SheetError) as e:
        sheet.parse("1: 8=6/3 9=1/1\n2: 4=1/30\n4: 1=r\nspeed: 3")
    text = str(e.value)
    assert "'9=1/1'" in text and "fret 30" in text and "bar 4 where bar 3" in text and "above the first bar" in text
    assert len(sheet.parse("1: 1=r\n5: 1=r", renumber=True).bars) == 2


def test_impossible_bars():
    out = sheet.problems(sheet.parse("1: 4=1/0 4=1/0\n2: 1=2/3t"))
    assert out == ["bar 1: 2/4 of 4/4", "bar 2: a tie on string 2 with no note before it"]
    out = sheet.problems(sheet.parse("video: abcdefghijk\n1: |: 1=r :|"))
    assert len(out) == 2 and "repeats" in out[0] and "bar time" in out[1]


def test_an_edit_leaves_the_other_bars_alone():
    song = sheet.build(sheet.parse("1: 1=6/0\n2: 1=5/0\n3: 1=4/0"))
    for m in song.tracks[0].measures:  # something a sheet does not show
        m.voices[0].beats[0].notes[0].velocity = gp.Velocities.fortissimo
    song = again(song)
    old = sheet.read(song)
    new = sheet.parse("1: 1=6/0\n+: 1=1/1\n2: 1=5/7\n3: 1=4/0", renumber=True)
    new.title = old.title
    assert sheet.changed(old, new) == ["bar 2 changed (now bars 2-3)"]
    after = again(sheet.build(new, onto=song))
    notes = [m.voices[0].beats[0].notes[0] for m in after.tracks[0].measures]
    assert [(n.string, n.value) for n in notes] == [(6, 0), (1, 1), (5, 7), (4, 0)]
    assert notes[0].velocity == notes[3].velocity == gp.Velocities.fortissimo != notes[2].velocity
    assert [h.start for h in after.measureHeaders] == [960, 4800, 8640, 12480]


def test_a_short_bar_of_the_converter_does_not_block_an_edit():
    base = sheet.parse("1: 4=1/0\n2: 1=1/0")
    new = sheet.parse("1: 4=1/0\n2: 2=1/0 4=1/0")
    assert sheet.problems(new, base) == ["bar 2: 3/4 of 4/4"]
    back = sheet.parse("video: abcdefghijk\n1 @5: 1=r\n2 @4: 1=r")
    assert sheet.problems(back) == ["bar 2: starts at 4.0 s, not after the bars before it"]
    assert sheet.problems(back, back) == []


def test_bar_times():
    s = sheet.parse("video: abcdefghijk\ntempo: 60\n1: 1=r\n2 @10: 1=r\n3: 1=r\n4 @20: 1=r\n5: 1=r")
    t = sheet.timing(s)
    assert t["measure_starts"] == [5, 10, 15, 20, 25] and t["measure_seconds"] == 5 and t["overlay_top"] == 1.0
    one = sheet.parse("video: abcdefghijk\ntempo: 60\n1 @2: 1=r\ntime: 3/4\n2: 2.=r\n3: 2.=r")
    assert sheet.timing(one, {"overlay_top": 0.6}) == {
        "video": "abcdefghijk",
        "measure_starts": [2, 6, 9],
        "measure_seconds": 3.5,
        "overlay_top": 0.6,
    }
    assert sheet.timing(sheet.parse("1: 1=r")) is None


def test_a_file_from_elsewhere_keeps_the_first_guitar():
    song = sheet.build(sheet.parse("1: 1=6/0"))
    bass = gp.Track(song, number=1, strings=[gp.GuitarString(i + 1, v) for i, v in enumerate([43, 38, 33, 28])])
    bass.measures = [gp.Measure(bass, song.measureHeaders[0])]
    guitar = song.tracks[0]
    guitar.number, guitar.name = 2, "Lead"
    song.tracks = [bass, guitar]
    got = gpfile.load(gpfile.dump(song))
    assert [t.name for t in got.tracks] == ["Lead"] and len(again(got).tracks[0].strings) == 6
    assert gpfile.facts(got) == {"measures": 1, "tempo": 100, "time_signature": "4/4", "capo": 0}
    with pytest.raises(gpfile.GpError, match="six-string"):
        gpfile.load(gpfile.dump(song), track=1)
    for data, why in ((b"PK\x03\x04rest", "export it as Guitar Pro 5"), (b"hello", "not a Guitar Pro")):
        with pytest.raises(gpfile.GpError, match=why):
            gpfile.load(io.BytesIO(data).getvalue())
