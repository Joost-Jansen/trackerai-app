"""The API on a temporary library: listing, timing, beat edits with backup and restore, the convert queue."""

import io
import json
import time
import zipfile

import db
import guitarpro as gp
import pytest
from fastapi.testclient import TestClient
from tabreader.assemble import TICKS_PER_QUARTER as Q
from tabreader.assemble import Beat, Measure, Song
from tabreader.export import Meta, write_gp5
from tabreader.parse import Column, Note

from app import Export, Jobs, create_app, import_export, purge


class Lib:
    """A logged-in client on a database of its own, with one song: "B" by "A", one bar (a chord, then a rest)."""

    def __init__(self, engine, client, folder):
        self.engine, self.c, self.folder = engine, client, folder
        self.uid = db.user_for_account(engine, 1)

    def get(self, *cols):
        return db.get_song(self.engine, self.uid, "abcdefghijk", *cols)

    def song(self):
        return gp.parse(io.BytesIO(self.get("gp5")["gp5"]))

    def set_song(self, song):
        out = io.BytesIO()
        gp.write(song, out, version=(5, 1, 0))
        db.update_song(self.engine, self.uid, "abcdefghijk", {"gp5": out.getvalue()})

    def orig(self):
        return self.get("orig_gp5")["orig_gp5"]


def export_folder(folder):
    """What the converter writes (index.json and the files it names): the way a song comes into the library."""
    chord = Column(x=0, notes=[Note(2, 2), Note(3, 2), Note(5, 0)])
    song = Song([Measure(1, [Beat(0, 2 * Q, chord), Beat(2 * Q, 2 * Q)])], 80, 4, 4)
    write_gp5(song, str(folder / "A - B.gp5"), Meta(title="B", artist="A"))
    (folder / "A - B.timing.json").write_text(json.dumps({"video": "abcdefghijk", "measure_starts": [1.5]}))
    (folder / "index.json").write_text(
        json.dumps({"abcdefghijk": {"file": "A - B.gp5", "timing": "A - B.timing.json", "title": "B", "artist": "A"}})
    )
    return folder


@pytest.fixture
def library(pg_url, tmp_path):
    engine = db.connect(pg_url)
    c = TestClient(create_app(engine, jobs=FakeJobs()), base_url="https://tabstealth.example", headers=ORIGIN)
    # the first account of an installation is its admin, who gets tabstealth on the first visit
    r = c.post("/api/auth/register", json={"username": "anna", "password": PASSWORD, "email": "anna@example.org"})
    assert r.status_code == 200, r.text
    assert c.get("/api/songs").json() == []
    lib = Lib(engine, c, tmp_path)
    import_export(engine, lib.uid, Export.folder(export_folder(tmp_path)))
    return lib


PASSWORD = "a-long-test-password-1"
ORIGIN = {"Origin": "https://tabstealth.example"}  # as a browser sends it: the CSRF origin check wants it


class FakeJobs(Jobs):
    def __init__(self):
        super().__init__(runner=lambda job, out: True)


def beat0(library):
    return library.song().tracks[0].measures[0].voices[0].beats[0]


def test_songs_and_timing(library):
    c = library.c
    songs = c.get("/api/songs").json()
    assert songs[0]["video"] == "abcdefghijk" and songs[0]["edited"] is False
    assert c.get("/api/songs/abcdefghijk/timing").json()["measure_starts"] == [1.5]
    assert c.get("/api/songs/nope/timing").status_code == 404


def test_edit_beat_keeps_backup_and_restores(library):
    c = library.c
    r = c.post(
        "/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 3}, "2": {"fret": "x"}, "5": {"fret": 0}}}
    )
    assert r.status_code == 200
    assert sorted((n.string, n.value, n.type.name) for n in beat0(library).notes) == [(1, 3, "normal"), (2, 0, "dead"), (5, 0, "normal")]
    assert library.orig() is not None
    assert c.get("/api/songs").json()[0]["edited"] is True
    # no notes at all turns the beat into a rest
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {}})
    assert beat0(library).status.name == "rest"
    c.post("/api/songs/abcdefghijk/restore")
    assert sorted(n.string for n in beat0(library).notes) == [2, 3, 5]


def test_every_technique_round_trips(library):
    c = library.c
    body = {
        "bar": 0,
        "beat": 0,
        "stroke": "arpeggio",
        "chord": "Dsus2",
        "notes": {
            "1": {"fret": 2, "hammer": True, "let_ring": True, "grace": {"fret": 0, "hammer": True}},
            "2": {"fret": 3, "slide": True, "vibrato": True, "grace": {"fret": "x", "slide": True}},
            "3": {"fret": 2, "tie": True, "palm_mute": True},
            "4": {"fret": 12, "harmonic": True, "ghost": True},
        },
    }
    assert c.post("/api/songs/abcdefghijk/beats", json=body).status_code == 200
    b = beat0(library)
    n = {x.string: x for x in b.notes}
    assert n[1].effect.hammer and n[1].effect.letRing and n[1].effect.grace.fret == 0
    assert n[1].effect.grace.transition.name == "hammer"
    assert n[2].effect.slides and n[2].effect.vibrato and n[2].effect.grace.isDead
    assert n[2].effect.grace.transition.name == "slide"
    assert n[3].type.name == "tie" and n[3].effect.palmMute
    assert n[4].effect.harmonic is not None and n[4].effect.ghostNote and n[4].value == 12
    assert b.effect.stroke.value == 16 and b.text == "Dsus2"
    # reading the beat back gives the same form
    got = c.get("/api/songs/abcdefghijk/beats/0/0").json()
    assert got["stroke"] == "arpeggio" and got["chord"] == "Dsus2"
    assert got["notes"]["1"]["grace"] == {"fret": 0, "slide": False, "hammer": True}
    assert got["notes"]["2"]["grace"]["fret"] == "x" and got["notes"]["2"]["slide"] is True
    assert got["notes"]["3"]["tie"] and got["notes"]["4"]["harmonic"] and got["notes"]["4"]["fret"] == 12
    assert c.get("/api/songs/abcdefghijk/beats/0/9").status_code == 404
    # switching techniques off clears them
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "stroke": "up", "notes": {"1": {"fret": 2}}})
    b = beat0(library)
    e = b.notes[0].effect
    assert not (e.hammer or e.letRing or e.slides or e.grace) and b.text is None
    assert b.effect.stroke.direction.name == "up" and b.effect.stroke.value == 64


def test_effects_the_form_does_not_show_are_kept(library):
    song = library.song()
    note = song.tracks[0].measures[0].voices[0].beats[0].notes[0]
    note.effect.staccato = True
    note.effect.trill = gp.TrillEffect(fret=5, duration=gp.Duration(value=16))
    library.set_song(song)
    c = library.c
    s = note.string
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {str(s): {"fret": 4}}})
    kept = [n for n in beat0(library).notes if n.string == s][0]
    assert kept.value == 4 and kept.effect.staccato and kept.effect.trill.fret == 5


def test_section_and_text_tab(library):
    c = library.c
    assert c.post("/api/songs/abcdefghijk/bars", json={"bar": 0, "section": "Chorus"}).status_code == 200
    assert library.song().measureHeaders[0].marker.title == "Chorus"
    c.post(
        "/api/songs/abcdefghijk/beats",
        json={"bar": 0, "beat": 0, "chord": "Am", "stroke": "down", "notes": {"2": {"fret": 1, "hammer": True}, "6": {"fret": "x"}}},
    )
    text = c.get("/api/songs/abcdefghijk/text").text
    assert "1 Chorus" in text and "Am" in text and "^" in text
    assert "B|1" in text and "E|x" in text
    c.post("/api/songs/abcdefghijk/bars", json={"bar": 0, "section": ""})
    assert library.song().measureHeaders[0].marker is None


def test_edit_rejects_bad_input(library):
    c = library.c
    assert c.post("/api/songs/abcdefghijk/beats", json={"bar": 5, "beat": 0, "notes": {}}).status_code == 404
    assert c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 30}}}).status_code == 400
    assert c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"7": {"fret": 1}}}).status_code == 422
    assert c.post("/api/songs/abcdefghijk/bars", json={"bar": 9, "section": "x"}).status_code == 404
    assert library.orig() is None  # nothing changed, so nothing counts as edited


def test_convert_queues_only_youtube_links(library):
    c = library.c
    assert c.post("/api/convert", json={"url": "https://evil.example/x"}).status_code == 400
    job = c.post("/api/convert", json={"url": "https://www.youtube.com/watch?v=gHRmuLWp-z4"}).json()
    for _ in range(50):
        if c.get("/api/jobs").json()[0]["status"] == "done":
            break
        time.sleep(0.02)
    assert c.get("/api/jobs").json()[0] == {**job, "status": "done"}


def test_undo_redo_and_restore(library):
    c = library.c
    frets = lambda: sorted((n.string, n.value) for n in beat0(library).notes)
    original = frets()
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 5}}})
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 7}}})
    assert frets() == [(1, 7)]
    assert c.get("/api/songs/abcdefghijk/history").json() == {"undo": 2, "redo": 0}
    assert c.post("/api/songs/abcdefghijk/undo").json() == {"undo": 1, "redo": 1}
    assert frets() == [(1, 5)]
    c.post("/api/songs/abcdefghijk/undo")
    assert frets() == original
    assert c.get("/api/songs").json()[0]["edited"] is False  # back to the converter's version
    assert c.post("/api/songs/abcdefghijk/undo").status_code == 409
    c.post("/api/songs/abcdefghijk/redo")
    c.post("/api/songs/abcdefghijk/redo")
    assert frets() == [(1, 7)]
    # restoring the original is a change of its own: undo brings the edit back
    c.post("/api/songs/abcdefghijk/restore")
    assert frets() == original
    c.post("/api/songs/abcdefghijk/undo")
    assert frets() == [(1, 7)]
    # a new change empties redo
    c.post("/api/songs/abcdefghijk/undo")
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"2": {"fret": 1}}})
    assert c.get("/api/songs/abcdefghijk/history").json()["redo"] == 0


def test_bend(library):
    c = library.c
    c.post(
        "/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"3": {"fret": 7, "bend": 100}, "2": {"fret": 8, "bend": 50}}}
    )
    n = {x.string: x for x in beat0(library).notes}
    assert max(p.value for p in n[3].effect.bend.points) == 4 and max(p.value for p in n[2].effect.bend.points) == 2
    got = c.get("/api/songs/abcdefghijk/beats/0/0").json()["notes"]
    assert got["3"]["bend"] == 100 and got["2"]["bend"] == 50
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"3": {"fret": 7}}})
    assert beat0(library).notes[0].effect.bend is None


def test_song_meta(library):
    c = library.c
    assert c.get("/api/songs").json()[0]["status"] == "new"
    c.patch("/api/songs/abcdefghijk", json={"status": "learning", "tags": [" Fingerstyle", "capo", "capo", ""], "favourite": True})
    s = c.get("/api/songs").json()[0]
    assert (s["status"], s["tags"], s["favourite"]) == ("learning", ["capo", "fingerstyle"], True)
    assert c.patch("/api/songs/abcdefghijk", json={"status": "done"}).status_code == 422
    assert c.patch("/api/songs/nope", json={"favourite": True}).status_code == 404


def test_practice_log_and_summary(library):
    c = library.c
    log = lambda day, sec, speed, whole=False: c.post(
        "/api/practice", json={"video": "abcdefghijk", "day": day, "seconds": sec, "speed": speed, "source": "tab", "whole_song": whole}
    )
    assert log("2026-10-26", 120, 0.6).status_code == 200
    log("2026-10-27", 300, 0.8, True)
    log("2026-10-28", 60, 1.0)
    log("2026-10-28", 30, 0.9, True)
    assert (
        c.post("/api/practice", json={"video": "nope", "day": "2026-10-28", "seconds": 5, "speed": 1, "source": "tab"}).status_code == 404
    )
    assert (
        c.post("/api/practice", json={"video": "abcdefghijk", "day": "28-10-2026", "seconds": 5, "speed": 1, "source": "tab"}).status_code
        == 422
    )
    p = c.get("/api/practice", params={"today": "2026-10-28"}).json()
    assert p["total_seconds"] == 510 and p["streak"] == 3
    assert p["days"][-1] == {"day": "2026-10-28", "seconds": 90}
    assert p["songs"][0]["best_speed"] == 0.9 and p["songs"][0]["last"] == "2026-10-28"
    assert [x["speed"] for x in p["speed"]["abcdefghijk"]] == [0.6, 0.8, 1.0]
    # not practised today yet: the streak runs up to yesterday
    assert c.get("/api/practice", params={"today": "2026-10-29"}).json()["streak"] == 3
    assert c.get("/api/practice", params={"today": "2026-10-31"}).json()["streak"] == 0
    s = c.get("/api/songs").json()[0]
    assert s["practised_seconds"] == 510 and s["last_practised"] == "2026-10-28"


def test_review_queue(library):
    db.update_song(library.engine, library.uid, "abcdefghijk", {"review": [{"bar": 0, "reasons": ["timing", "low_confidence"]}]})
    c = library.c
    assert c.get("/api/songs").json()[0]["to_review"] == 1
    assert c.get("/api/songs/abcdefghijk/review").json() == [{"bar": 0, "reasons": ["timing", "low_confidence"], "checked": False}]
    assert c.post("/api/songs/abcdefghijk/review", json={"bar": 0, "checked": True}).json()[0]["checked"] is True
    assert c.get("/api/songs").json()[0]["to_review"] == 0
    c.post("/api/songs/abcdefghijk/review", json={"bar": 0, "checked": False})
    assert c.get("/api/songs").json()[0]["to_review"] == 1


def test_collection_videos_and_pdfs(library, monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "youtube_title", lambda vid: "Hotel California Solo - Eagles | Lick")
    c = library.c
    v = c.post("/api/library/video", json={"url": "https://youtu.be/AbCdEfGhIjK?t=3"}).json()
    assert (v["video"], v["kind"], v["title"], v["artist"]) == ("AbCdEfGhIjK", "video", "Hotel California Solo", "Eagles")
    assert c.post("/api/library/video", json={"url": "https://youtu.be/AbCdEfGhIjK"}).status_code == 409
    assert c.post("/api/library/video", json={"url": "https://example.com/x"}).status_code == 400
    # a PDF: only real PDFs, kept in the database and served inline, framable by tabstealth's own page
    assert c.post("/api/library/pdf", content=b"hello", params={"title": "x"}).status_code == 400
    p = c.post("/api/library/pdf", content=b"%PDF-1.4 test", params={"title": "Blues licks", "artist": "Me"}).json()
    assert p["kind"] == "pdf" and p["title"] == "Blues licks"
    r = c.get(f"/api/songs/{p['video']}/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    kinds = {s["video"]: s["kind"] for s in c.get("/api/songs").json()}
    assert kinds == {"abcdefghijk": "tab", "AbCdEfGhIjK": "video", p["video"]: "pdf"}
    # a saved video can be converted later; a PDF cannot be converted
    assert c.post("/api/songs/AbCdEfGhIjK/convert").json()["url"].endswith("v=AbCdEfGhIjK")
    assert c.post(f"/api/songs/{p['video']}/convert").status_code == 400
    # removing takes it out of the library, with its tab and edit history
    assert c.delete(f"/api/songs/{p['video']}").json() == {"ok": True}
    assert p["video"] not in {s["video"] for s in c.get("/api/songs").json()}
    c.delete("/api/songs/abcdefghijk")
    assert c.get("/api/songs/abcdefghijk/tab").status_code == 404


def test_reanalysing_a_tab_asks_before_replacing_edits(library):
    c = library.c
    assert c.post("/api/songs/abcdefghijk/convert").json()["args"] == []
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 5}}})
    assert c.post("/api/songs/abcdefghijk/convert").status_code == 409
    job = c.post("/api/songs/abcdefghijk/convert", json={"overwrite_edits": True}).json()
    assert job["args"] == ["--overwrite-edits"]


def test_the_converter_takes_only_youtube_ids():
    from tabreader.cli import video_id

    assert video_id("https://www.youtube.com/watch?v=xiStivoN7VU&list=PLqEL0mkpjnMOFPIzI-Ey64hMr5dFETAHr") == "xiStivoN7VU"
    assert video_id("AAdFeO0WmZA") == "AAdFeO0WmZA"
    with pytest.raises(ValueError):
        video_id("gHRmuLWp-z4 4ybm89TTwvE")


def test_song_and_artist_come_out_of_any_title_style():
    from tabreader.cli import split_title

    assert split_title("Fake Plastic Trees - Radiohead | Fingerstyle Guitar | TAB + Chords", "Kenneth Acoustic") == (
        "Fake Plastic Trees",
        "Radiohead",
    )
    assert split_title("Stevie Wonder - Isn't She Lovely Fingerstyle Guitar with TAB | Guitartime", "Guitartime") == (
        "Isn't She Lovely",
        "Stevie Wonder",
    )
    assert split_title("Stop This Train Guitar Cover John Mayer \N{GUITAR}|Tabs + Chords|", "x") == ("Stop This Train", "John Mayer")
    lesson = "Mia and Sebastian's Theme (La La Land) - Full Tutorial with TAB - Classical Guitar"
    assert split_title(lesson, "Robert Lunn") == ("Mia and Sebastian's Theme (La La Land)", "")
    # the cover words in brackets between song and player
    title = "Je Te Laisserai Des Mots (Guitar cover, tabs) Emilia Morawska"
    assert split_title(title, "Emcia Guitar Channel") == ("Je Te Laisserai Des Mots", "Emilia Morawska")


def login(lib, name):
    """Another account, logged in on a client of its own."""
    accounts = lib.c.app.state.accounts
    anna = accounts.by_username("anna")
    accounts.set_registration_mode(anna, "open")
    accounts.register(name, PASSWORD, "wealth", email=f"{name}@example.org")
    c = TestClient(lib.c.app, base_url="https://tabstealth.example", headers=ORIGIN)
    assert c.post("/api/auth/login", json={"username": name, "password": PASSWORD}).status_code == 200
    return c, accounts, anna


def test_only_accounts_given_tabstealth_and_only_their_own_songs(library):
    bob, accounts, anna = login(library, "bob")
    r = bob.get("/api/songs")
    assert r.status_code == 403 and r.json()["code"] == "app_not_available"
    accounts.set_app(anna, accounts.by_username("bob")["id"], "tabstealth", enabled=True)
    assert bob.get("/api/songs").json() == []  # anna's song is hers
    assert bob.get("/api/songs/abcdefghijk/tab").status_code == 404
    assert bob.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {}}).status_code == 404
    assert TestClient(library.c.app).get("/api/songs").status_code == 401  # and nothing without a login


def test_taking_tabstealth_away_deletes_the_library(library):
    bob, accounts, anna = login(library, "bob")
    bob_id = accounts.by_username("bob")["id"]
    accounts.set_app(anna, bob_id, "tabstealth", enabled=True)
    bob.post("/api/library/video", json={"url": "AbCdEfGhIjK", "title": "Lick"})
    uid = int(accounts.local_key(bob_id, "tabstealth"))
    assert db.list_songs(library.engine, uid)
    accounts.set_app(anna, bob_id, "tabstealth", enabled=False)
    assert purge(library.engine, accounts) == 1
    assert db.list_songs(library.engine, uid) == [] and len(library.c.get("/api/songs").json()) == 1


def test_importing_a_library_export(library, tmp_path):
    (tmp_path / "mac").mkdir()
    folder = export_folder(tmp_path / "mac")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        index = json.loads((folder / "index.json").read_text())
        index["pdf-0123456789"] = {"kind": "pdf", "file": "files/pdf-0123456789.pdf", "title": "Scales", "artist": ""}
        index["ZyXwVuTsRqP"] = {"kind": "video", "title": "Lick", "artist": "Me"}
        z.writestr("index.json", json.dumps(index))
        for n in ("A - B.gp5", "A - B.timing.json"):
            z.write(folder / n, n)
        z.writestr("files/pdf-0123456789.pdf", b"%PDF-1.4 scales")
        z.writestr("../../etc/evil", b"x")  # only what the index names is read
        z.writestr(
            "meta.json", json.dumps({"abcdefghijk": {"status": "learning", "tags": ["fingerstyle"], "favourite": True, "checked": [0]}})
        )
        practice = {"video": "abcdefghijk", "day": "2026-10-20", "seconds": 120, "speed": 0.75, "source": "tab", "bars": [1, 4]}
        z.writestr("practice.jsonl", json.dumps(practice) + "\n")
    c = library.c
    c.post("/api/songs/abcdefghijk/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 7}}})  # an edit here
    r = c.post("/api/library/import", content=buf.getvalue()).json()
    assert sorted(r["songs"]) == ["ZyXwVuTsRqP", "pdf-0123456789"] and r["kept_edits"] == ["abcdefghijk"] and r["practice"] == 1
    assert c.post("/api/library/import", content=buf.getvalue()).json()["practice"] == 0  # twice counts once
    assert [n.value for n in beat0(library).notes if n.string == 1] == [7]  # the edit stayed
    c.post("/api/library/import?overwrite_edits=true", content=buf.getvalue())
    songs = {s["video"]: s for s in c.get("/api/songs").json()}
    assert (songs["abcdefghijk"]["status"], songs["abcdefghijk"]["tags"], songs["abcdefghijk"]["favourite"]) == (
        "learning",
        ["fingerstyle"],
        True,
    )
    assert songs["abcdefghijk"]["edited"] is False and songs["ZyXwVuTsRqP"]["kind"] == "video"
    assert c.get("/api/songs/pdf-0123456789/pdf").content.startswith(b"%PDF")
    assert c.get("/api/practice").json()["total_seconds"] == 120
    assert c.post("/api/library/import", content=b"not a zip").status_code == 400


def test_a_tab_without_a_video(library, tmp_path):
    # written out from a sheet, not read from a video: no timing, and nothing to convert
    (tmp_path / "sheet").mkdir()
    folder = export_folder(tmp_path / "sheet")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("index.json", json.dumps({"tab-0123456789": {"kind": "tab", "file": "City.gp5", "title": "City", "artist": "Me"}}))
        z.write(folder / "A - B.gp5", "City.gp5")
    c = library.c
    assert c.post("/api/library/import", content=buf.getvalue()).json()["songs"] == ["tab-0123456789"]
    assert {s["video"]: s["kind"] for s in c.get("/api/songs").json()}["tab-0123456789"] == "tab"
    assert c.get("/api/songs/tab-0123456789/tab").content == (folder / "A - B.gp5").read_bytes()
    assert c.get("/api/songs/tab-0123456789/timing").status_code == 404
    assert c.post("/api/songs/tab-0123456789/convert").status_code == 400


def test_a_download_youtube_refuses_is_tried_again(monkeypatch, tmp_path):
    # YouTube sometimes answers 403 for a moment; the same download works a little later
    import subprocess

    from tabreader import cli

    answers = [
        subprocess.CompletedProcess([], 1, "", "ERROR: unable to download video data: HTTP Error 403: Forbidden"),
        subprocess.CompletedProcess([], 0, "", ""),
    ]
    monkeypatch.setattr(cli, "yt", lambda args, cookies: answers.pop(0))
    waits = []
    cli.download_video(tmp_path / "video.mp4", "https://youtu.be/x", None, lambda m: None, wait=waits.append)
    assert not answers and len(waits) == 1

    # any other error, or still 403 after a few tries, fails with yt-dlp's message
    monkeypatch.setattr(cli, "yt", lambda args, cookies: subprocess.CompletedProcess([], 1, "", "ERROR: Video unavailable"))
    with pytest.raises(RuntimeError, match="Video unavailable"):
        cli.download_video(tmp_path / "video.mp4", "https://youtu.be/x", None, lambda m: None, wait=waits.append)
    forbidden = subprocess.CompletedProcess([], 1, "", "ERROR: HTTP Error 403: Forbidden")
    monkeypatch.setattr(cli, "yt", lambda args, cookies: forbidden)
    with pytest.raises(RuntimeError, match="403"):
        cli.download_video(tmp_path / "video.mp4", "https://youtu.be/x", None, lambda m: None, wait=waits.append)


def test_notes_are_one_free_text_of_your_own(library):
    # songs you can play without a video for them: a list in your own words, with headings as you like
    assert library.c.get("/api/notes").json() == {"text": ""}
    text = "Guitar songs\nHotel California - the Eagles\n\nStill to learn:\nAutumn leaves"
    assert library.c.put("/api/notes", json={"text": text}).json() == {"text": text}
    assert library.c.get("/api/notes").json() == {"text": text}
    assert library.c.put("/api/notes", json={"text": "x" * 20_001}).status_code == 422  # a list, not a book

    bob, accounts, anna = login(library, "bob")
    accounts.set_app(anna, accounts.by_username("bob")["id"], "tabstealth", enabled=True)
    assert bob.get("/api/notes").json() == {"text": ""}  # anna's notes are hers
    assert TestClient(library.c.app).get("/api/notes").status_code == 401
    # and they go with the account
    db.delete_user(library.engine, library.uid)
    assert db.get_notes(library.engine, library.uid) == ""


def test_upload_a_guitar_pro_file(library):
    c = library.c
    r = c.post("/api/library/gp?title=Mine", content=library.get("gp5")["gp5"])
    assert r.status_code == 200, r.text
    key = r.json()["video"]
    assert key.startswith("tab-") and r.json()["title"] == "Mine" and r.json()["artist"] == "A"
    s = next(x for x in c.get("/api/songs").json() if x["video"] == key)
    assert (s["kind"], s["measures"], s["tempo"], s["time_signature"]) == ("tab", 1, 80, "4/4")
    assert c.post(f"/api/songs/{key}/beats", json={"bar": 0, "beat": 0, "notes": {"1": {"fret": 3}}}).status_code == 200
    r = c.post("/api/library/gp", content=b"PK\x03\x04")
    assert r.status_code == 400 and "Guitar Pro 5" in r.json()["detail"]
