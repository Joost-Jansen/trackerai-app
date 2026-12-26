"""The library tool: add, pull and push on a database of its own."""

import db
import library
import pytest
from tabreader import gpfile, sheet

TAB = "title: One\nartist: Me\n1: 1=6/0\n2: 1=5/0 ?blurry\n"


@pytest.fixture
def lib(pg_url):
    engine = db.connect(pg_url)
    db.create_schema(engine)
    return engine, db.user_for_account(engine, 1)


def test_add_pull_push_undo(lib, monkeypatch):
    engine, uid = lib
    key = library.add(engine, uid, library.checked(TAB))
    row = db.get_song(engine, uid, key)
    assert key.startswith("tab-") and row["title"] == "One" and row["measures"] == 2 and row["timing"] is None
    assert row["review"] == [{"bar": 1, "reasons": ["blurry"]}] and row["flagged"] == 1

    text = sheet.dump(library.pull(engine, uid, key))
    assert library.push(engine, uid, key, text) == []
    new = text.replace("5/0", "5/3").replace("?blurry", "")
    assert library.push(engine, uid, key, new, dry_run=True) == ["bar 2 changed", "review queue"]
    assert db.get_song(engine, uid, key)["gp5"] == row["gp5"]
    library.push(engine, uid, key, new)
    now = db.get_song(engine, uid, key)
    assert sheet.read(gpfile.load(now["gp5"])).bars[1].beats[0].notes[0].fret == 3 and now["review"] == []
    with pytest.raises(library.Refused, match="pull again"):
        library.push(engine, uid, key, new.replace("5/3", "5/4"))
    assert db.counts(engine, uid, key)["undo"] == 1 and db.step(engine, uid, key, "undo", "redo")
    assert db.get_song(engine, uid, key)["gp5"] == row["gp5"]


def test_a_tab_for_a_saved_video(lib):
    engine, uid = lib
    db.put_song(engine, uid, "abcdefghijk", {"kind": "video", "title": "Saved", "artist": ""})
    text = "title: One\nvideo: abcdefghijk\ntempo: 60\n1 @2: 1=6/0\n2: 1=5/0\n"
    assert library.add(engine, uid, library.checked(text)) == "abcdefghijk"
    assert db.get_song(engine, uid, "abcdefghijk")["timing"]["measure_starts"] == [2, 6]
    with pytest.raises(library.Refused, match="already"):
        library.add(engine, uid, library.checked(text))
    pulled = sheet.dump(library.pull(engine, uid, "abcdefghijk"))
    assert "1 @2.0: " in pulled and "2 @6.0: " in pulled
    library.push(engine, uid, "abcdefghijk", pulled.replace("2 @6.0: ", "+: 1=r\n2 @10: "))
    row = db.get_song(engine, uid, "abcdefghijk")
    assert row["timing"]["measure_starts"] == [2, 6, 10] and row["measures"] == 3


def test_only_on_this_computer():
    with pytest.raises(library.Refused, match="this computer"):
        library.connect("postgresql://u:p@db.example.com/tabstealth")


def test_check_and_preview(tmp_path, capsys):
    f = tmp_path / "one.txt"
    f.write_text(TAB)
    assert library.main(["check", str(f)]) == 0 and "2 bars, fine; 1 marked" in capsys.readouterr().out
    assert library.main(["preview", str(f), "-o", str(tmp_path / "p.html")]) == 0
    assert "alphaTab" in (tmp_path / "p.html").read_text()
    f.write_text("title: One\n1: 2=6/0\n")
    assert library.main(["check", str(f)]) == 1 and "bar 1: 2/4 of 4/4" in capsys.readouterr().err
