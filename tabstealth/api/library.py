"""Add and change tabs in the tabstealth library on this computer, from a chat or a terminal.

  python library.py list [WORDS]             the songs and their keys
  python library.py check SHEET              read a sheet (tabreader/sheet.py has the format) and list what is wrong
  python library.py preview SHEET|KEY -o X.html   the tab as notation, to compare with the source
  python library.py add SHEET                a new song from a sheet
  python library.py add FILE.gp5 [--title --artist --track N] [--video ID --at BAR=SECONDS ...]
  python library.py convert URL              the converter, for a video that shows its tab
  python library.py pull KEY -o SHEET        a song as a sheet, to change
  python library.py push KEY SHEET [--dry-run]    put the changes in; undo in the app takes them back

Only for a database on this computer (DATABASE_URL, or else the development one).
"""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path

import db
from sqlalchemy import select
from sqlalchemy.engine import make_url
from tabreader import gpfile, sheet
from tabreader.ascii import gp5_to_ascii

LOCAL = "postgresql://postgres:dev@127.0.0.1:55432/tabstealth"
VIDEO = re.compile(r"[\w-]{11}")
PREVIEW = """<!doctype html><meta charset="utf-8"><title>Preview</title>
<style>body{{margin:16px;background:#fff}}</style><div id="tab"></div>
<script src="https://cdn.jsdelivr.net/npm/@coderline/alphatab@1.3.1/dist/alphaTab.min.js"></script>
<script>
const at = new alphaTab.AlphaTabApi(document.getElementById("tab"), {{
  core: {{ fontDirectory: "https://cdn.jsdelivr.net/npm/@coderline/alphatab@1.3.1/dist/font/", enableLazyLoading: false }},
  display: {{ staveProfile: "Tab", scale: 1.1 }},
  notation: {{ rhythmMode: "ShowWithBars" }},
}});
at.load(Uint8Array.from(atob("{data}"), (c) => c.charCodeAt(0)));
</script>
"""


class Refused(Exception):
    """Nothing was changed; the message says why."""


def connect(url: str):
    if make_url(url).host not in ("localhost", "127.0.0.1", "::1"):
        raise Refused("this only works on a database on this computer")
    return db.connect(url)


def only_user(engine, uid: int | None) -> int:
    if uid is not None:
        return uid
    with engine.connect() as c:
        ids = list(c.execute(select(db.users.c.id)).scalars())
    if len(ids) != 1:
        raise Refused(f"{len(ids)} users in this library: choose one with --user ({', '.join(map(str, ids))})")
    return ids[0]


def version(gp5: bytes) -> str:
    return hashlib.sha256(gp5).hexdigest()[:12]


def checked(text: str, base: sheet.Sheet | None = None, renumber: bool = False) -> sheet.Sheet:
    s = sheet.parse(text, renumber)
    if s.video and not VIDEO.fullmatch(s.video):
        raise sheet.SheetError(f"video: {s.video!r} is not a YouTube id (11 characters)")
    wrong = sheet.problems(s, base)
    if wrong:
        raise sheet.SheetError("\n".join(wrong))
    return s


def add(engine, uid: int, s: sheet.Sheet, song=None) -> str:
    """A new song: under its video, or as a tab of its own. A video saved without a tab gets the tab."""
    if not s.title:
        raise Refused("the tab needs a title")
    key = s.video or f"tab-{uuid.uuid4().hex[:10]}"
    have = db.get_song(engine, uid, key, "kind")
    if have and have["kind"] != "video":
        raise Refused(f"{key} is in the library already: change it with pull and push")
    song = song or sheet.build(s)
    review = sheet.review(s)
    db.put_song(
        engine,
        uid,
        key,
        {
            "kind": "tab",
            "title": s.title[:200],
            "artist": s.artist[:200],
            "converted": date.today().isoformat(),
            "gp5": gpfile.dump(song),
            "timing": sheet.timing(s),
            "review": review,
            "flagged": len(review),
            **gpfile.facts(song),
        },
    )
    return key


def pull(engine, uid: int, key: str) -> sheet.Sheet:
    row = db.get_song(engine, uid, key)
    if not row or not row["gp5"]:
        raise Refused(f"no tab with the key {key}")
    open_bars = [r for r in row["review"] or [] if r["bar"] not in (row["checked"] or [])]
    s = sheet.read(gpfile.load(row["gp5"]), row["timing"], open_bars)
    # the library's title is the one you see; the file's own may be cut or old
    return replace(s, title=row["title"], artist=row["artist"], base=version(row["gp5"]))


def push(engine, uid: int, key: str, text: str, dry_run: bool = False, renumber: bool = False) -> list[str]:
    """Put a changed sheet back, as one step for undo. Returns what changed."""
    old = pull(engine, uid, key)
    new = checked(text, old, renumber)
    if new.base != old.base:
        raise Refused("the tab changed since this sheet was pulled (or it has no base line): pull again")
    if new.video != old.video:
        raise Refused("a push cannot change the video")
    what = sheet.changed(old, new)
    moved = [b.at for b in old.bars] != [b.at for b in new.bars]
    marks = sheet.review(old) != sheet.review(new)
    if moved:
        what.append("bar times in the video")
    if marks:
        what.append("review queue")
    if dry_run or not what:
        return what
    row = db.get_song(engine, uid, key, "gp5", "timing")
    song = sheet.build(new, onto=gpfile.load(row["gp5"]))
    values = {"title": new.title[:200], "artist": new.artist[:200], **gpfile.facts(song)}
    if moved:
        values["timing"] = sheet.timing(new, row["timing"])
    if marks or len(old.bars) != len(new.bars):
        values |= {"review": sheet.review(new), "checked": [], "flagged": len(sheet.review(new))}
    if sheet.changed(old, new):
        db.save_edit(engine, uid, key, row["gp5"], gpfile.dump(song))
    db.update_song(engine, uid, key, values)
    return what


def convert(engine, uid: int, url: str) -> dict:
    from app import Export, import_export

    with tempfile.TemporaryDirectory(prefix="tabstealth-") as out:
        subprocess.run([sys.executable, "-m", "tabreader", url, "--out", out], cwd=Path(__file__).parent, check=False)
        return import_export(engine, uid, Export.folder(Path(out)))


def times(pairs: list[str]) -> dict[int, float]:
    try:
        return {int(a): float(b) for a, b in (p.split("=") for p in pairs)}
    except ValueError:
        raise Refused("--at takes BAR=SECONDS, such as --at 1=3.82") from None


def from_file(a) -> tuple[sheet.Sheet, object]:
    song = gpfile.load(Path(a.file).read_bytes(), a.track)
    s = sheet.read(song)
    at = times(a.at)
    s.bars = [replace(b, at=at.get(i)) for i, b in enumerate(s.bars, 1)]
    s = replace(s, title=a.title or s.title, artist=a.artist or s.artist, video=a.video)
    song.title, song.artist = s.title, s.artist
    wrong = [p for p in sheet.problems(s, s)]  # its bars are the author's business; the video and its times are not
    if wrong:
        raise sheet.SheetError("\n".join(wrong))
    return s, song


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="library.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--user", type=int, help="whose library, when there are more")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("words", nargs="*")
    p = sub.add_parser("check")
    p.add_argument("file")
    p = sub.add_parser("preview")
    p.add_argument("what", help="a sheet, or a song's key")
    p.add_argument("-o", "--output", required=True)
    p = sub.add_parser("add")
    p.add_argument("file")
    for name in ("--title", "--artist", "--video"):
        p.add_argument(name, help="for a Guitar Pro file")
    p.add_argument("--track", type=int, help="which track of a Guitar Pro file (from 1)")
    p.add_argument("--at", action="append", default=[], metavar="BAR=SECONDS")
    p = sub.add_parser("convert")
    p.add_argument("url")
    p = sub.add_parser("pull")
    p.add_argument("key")
    p.add_argument("-o", "--output", required=True)
    p = sub.add_parser("push")
    p.add_argument("key")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="only say what would change")
    p.add_argument("--renumber", action="store_true", help="bars were removed: do not check the bar numbers")
    a = ap.parse_args(argv)
    try:
        run(a)
    except (Refused, sheet.SheetError, gpfile.GpError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


def run(a) -> None:
    if a.cmd == "check":
        s = checked(Path(a.file).read_text())
        print(f"{len(s.bars)} bars, fine; {len(sheet.review(s))} marked as unsure\n")
        print(gp5_to_ascii(io.BytesIO(gpfile.dump(sheet.build(s)))))
        return
    if a.cmd == "preview" and Path(a.what).is_file():
        return preview(gpfile.dump(sheet.build(checked(Path(a.what).read_text()))), a.output)
    engine = connect(os.environ.get("DATABASE_URL") or LOCAL)
    uid = only_user(engine, a.user)
    if a.cmd == "list":
        for r in db.list_songs(engine, uid):
            line = f"{r['key']:15} {r['kind']:6} {r['measures'] or '-':>4}  {r['title']} - {r['artist']}"
            if all(w.lower() in line.lower() for w in a.words):
                print(line)
    elif a.cmd == "preview":
        row = db.get_song(engine, uid, a.what, "gp5")
        if not row or not row["gp5"]:
            raise Refused(f"no sheet and no song called {a.what}")
        preview(row["gp5"], a.output)
    elif a.cmd == "add":
        if re.search(r"\.gp\w?$", a.file, re.I):
            s, song = from_file(a)
        else:
            s, song = checked(Path(a.file).read_text()), None
        print(f"added {add(engine, uid, s, song)}")
    elif a.cmd == "convert":
        print(json.dumps(convert(engine, uid, a.url)))
    elif a.cmd == "pull":
        s = pull(engine, uid, a.key)
        Path(a.output).write_text(sheet.dump(s))
        print(f"{len(s.bars)} bars in {a.output}")
    elif a.cmd == "push":
        what = push(engine, uid, a.key, Path(a.file).read_text(), a.dry_run, a.renumber)
        print(("would change: " if a.dry_run else "changed: ") + "; ".join(what) if what else "nothing to change")


def preview(gp5: bytes, output: str) -> None:
    Path(output).write_text(PREVIEW.format(data=base64.b64encode(gp5).decode()))
    print(output)


if __name__ == "__main__":
    sys.exit(main())
