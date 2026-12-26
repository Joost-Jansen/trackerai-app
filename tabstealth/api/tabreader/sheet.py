"""A tab as plain text (a "sheet"), for writing and changing tabs outside the app: one line per bar.

  title: City of Stars
  artist: La La Land
  tempo: 100
  time: 4/4
  capo: 0
  tuning: 40 45 50 55 59 64      MIDI pitches, low to high; leave out for standard
  ring: yes                      every note rings on, unless marked -
  video: abcdefghijk             the YouTube id; then bars need times (@)

  [Verse]
  1 @3.82: |: 8=6/3+3/0 8=5/1 4.=4/0s 8t=r ... :|x3   ?frets hard to read
  2: =1
  time: 3/4

A beat is LENGTH=NOTES. Length: 1 2 4 8 16 32 64, then "." dotted, "t" triplet, "(5:4)" another tuplet.
Notes: "r" a rest, or STRING/FRET joined by "+" (string 1 = high e, fret 0-24 or x), each with any of
  h hammer-on/pull-off to the next   s slide to the next   t tied to the previous   r let ring   - no let ring
  m palm mute   g ghost   * harmonic   ~ vibrato   ! staccato   b half bend   B full bend
A grace note goes before the fret: 2/(3h)5, with h or s for how it moves on.
After the notes: ^ downstroke, v upstroke, % arpeggio, then "Am7" a chord name.
A bar: "|:" and ":|" repeat ("x3" = played three times), "alt=1" an ending (a sum: 1 first, 2 second, 4 third),
"=5" the same beats as bar 5, "@12.5" when it starts in the video (seconds), "?why" to put it in the review queue.
A bar without a number is "+:", for one put in between.
"""

import re
import statistics
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from fractions import Fraction

import guitarpro as gp

STANDARD = (40, 45, 50, 55, 59, 64)
FLAGS = "hstrmg*~!bB-"
BAR = re.compile(r"^(\d+|\+)(?:\s*@(\d+(?:\.\d+)?))?\s*:(?!\|)\s*(.*)$")
BEAT = re.compile(r'^(1|2|4|8|16|32|64)(\.?)(t|\(\d+:\d+\))?=([^\s"^v%]+)([\^v%]?)(?:"([^"]*)")?$')
NOTE = re.compile(r"^([1-6])/(?:\((x|\d+)([hs]?)\))?(x|\d+)([hstrmg*~!bB-]*)$")
CLOSE = re.compile(r"^:\|(?:x(\d+))?$")
STROKES = {"^": "down", "v": "up", "%": "arpeggio"}


class SheetError(ValueError):
    """Everything wrong with a sheet, a line each."""


@dataclass(frozen=True)
class Note:
    string: int
    fret: int | str  # "x" for a dead note
    flags: str = ""  # sorted; "r" when it rings, never "-"
    grace: tuple[int | str, str] | None = None  # fret, and h, s or ""


@dataclass(frozen=True)
class Beat:
    value: int
    dotted: bool = False
    tuplet: tuple[int, int] = (1, 1)
    notes: tuple[Note, ...] = ()
    stroke: str | None = None
    chord: str | None = None

    @property
    def length(self) -> Fraction:
        """In whole notes."""
        return Fraction(1, self.value) * (Fraction(3, 2) if self.dotted else 1) * Fraction(self.tuplet[1], self.tuplet[0])


@dataclass(frozen=True)
class Bar:
    beats: tuple[Beat, ...]
    time: tuple[int, int] = (4, 4)
    section: str | None = None
    opens: bool = False
    plays: int = 0  # at a repeat's end: how often it is played in all
    alt: int = 0
    at: float | None = None
    unsure: str | None = None


@dataclass
class Sheet:
    bars: list[Bar]
    title: str = ""
    artist: str = ""
    tempo: int = 100
    capo: int = 0
    tuning: tuple[int, ...] = STANDARD
    video: str | None = None
    base: str | None = None  # which version of the tab a pulled sheet was made from
    extra: dict = field(default_factory=dict)


# ── text to sheet ──────────────────────────────────────────────────────────────


def _fret(v: str) -> int | str:
    if v != "x" and int(v) > 24:
        raise ValueError(f"fret {v} is above 24")
    return v if v == "x" else int(v)


def _note(text: str, ring: bool) -> Note:
    m = NOTE.match(text)
    if not m:
        raise ValueError(f"cannot read the note {text!r}")
    string, gfret, gmove, fret, flags = m.groups()
    on = set(flags)
    if ring and fret != "x" and "-" not in on:
        on.add("r")
    if {"b", "B"} <= on:
        raise ValueError(f"{text!r} has two bends")
    return Note(int(string), _fret(fret), "".join(sorted(on - {"-"})), (_fret(gfret), gmove) if gfret else None)


def _beat(text: str, ring: bool) -> Beat:
    m = BEAT.match(text)
    if not m:
        raise ValueError(f"cannot read the beat {text!r}")
    value, dot, tup, notes, stroke, chord = m.groups()
    tuplet = (1, 1)
    if tup == "t":
        tuplet = (3, 2)
    elif tup:
        a, b = tup[1:-1].split(":")
        tuplet = (int(a), int(b))
        if tuplet not in gp.Tuplet.supportedTuplets:
            raise ValueError(f"no such tuplet: {tup}")
    parsed = () if notes == "r" else tuple(sorted((_note(n, ring) for n in notes.split("+")), key=lambda n: n.string))
    if len({n.string for n in parsed}) < len(parsed):
        raise ValueError(f"two notes on one string in {text!r}")
    return Beat(int(value), bool(dot), tuplet, parsed, STROKES.get(stroke) if parsed else None, chord or None)


def _time(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2})/(1|2|4|8|16|32)", text)
    if not m or not 1 <= int(m[1]) <= 32:
        raise ValueError(f"no such time signature: {text}")
    return int(m[1]), int(m[2])


def parse(text: str, renumber: bool = False) -> Sheet:
    """Read a sheet; SheetError lists every line that is wrong. Bar numbers must run on from 1 (a skipped line in the
    source shows up that way), unless `renumber`."""
    head: dict[str, str] = {}
    bars: list[Bar] = []
    errors: list[str] = []
    time, section, number = (4, 4), None, 0
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip() or None
                continue
            m = BAR.match(line)
            if m:
                label, at, rest = m.groups()
                rest, _, why = rest.partition("?")
                bar = _bar(rest, bars, time, head.get("ring") == "yes")
                bar = replace(bar, section=section, at=float(at) if at else None, unsure=why.strip() or None)
                bars.append(bar)
                section = None
                if label != "+":
                    number += 1
                    if int(label) != number and not renumber:
                        errors.append(f"line {ln}: bar {label} where bar {number} was expected")
                        number = int(label)
                continue
            key, sep, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep or not re.fullmatch(r"[a-z]+", key):
                raise ValueError(f"cannot read {line[:60]!r}")
            if key == "time":
                time = _time(value)
            elif bars:
                raise ValueError(f"{key!r} belongs above the first bar")
            else:
                head[key] = value
        except ValueError as e:
            errors.append(f"line {ln}: {e}")
            if BAR.match(line):  # keep counting, so one bad bar is one error
                bars.append(Bar((), time))
                number += 1
    sheet = Sheet(bars)
    try:
        sheet = Sheet(
            bars,
            title=head.pop("title", ""),
            artist=head.pop("artist", ""),
            tempo=int(head.pop("tempo", 100)),
            capo=int(head.pop("capo", 0)),
            tuning=tuple(int(x) for x in head.pop("tuning", "").split()) or STANDARD,
            video=head.pop("video", None) or None,
            base=head.pop("base", None),
        )
        if len(sheet.tuning) != 6:
            errors.append("tuning needs six pitches, low to high")
        if not 20 <= sheet.tempo <= 400:
            errors.append(f"tempo {sheet.tempo} is not between 20 and 400")
        if not 0 <= sheet.capo <= 12:
            errors.append(f"capo {sheet.capo} is not between 0 and 12")
    except ValueError as e:
        errors.append(f"heading: {e}")
    head.pop("ring", None)
    errors += [f"unknown heading {k!r}" for k in head]
    if not bars:
        errors.append("no bars")
    if errors:
        raise SheetError("\n".join(errors))
    return sheet


def _bar(text: str, before: list[Bar], time: tuple[int, int], ring: bool) -> Bar:
    beats: list[Beat] = []
    opens, plays, alt = False, 0, 0
    for tok in re.findall(r'(?:[^\s"]|"[^"]*")+', text):
        close = CLOSE.match(tok)
        if tok == "|:":
            opens = True
        elif close:
            plays = int(close[1] or 2)
            if plays < 2:
                raise ValueError("a repeat is played at least twice")
        elif tok.startswith("alt="):
            alt = int(tok[4:])
        elif tok.startswith("="):
            n = int(tok[1:])
            if not 1 <= n <= len(before):
                raise ValueError(f"no bar {n} before this one")
            beats += before[n - 1].beats
        else:
            beats.append(_beat(tok, ring))
    if not beats:
        raise ValueError("a bar without beats (write a rest, such as 1=r)")
    return Bar(tuple(beats), time, opens=opens, plays=plays, alt=alt)


def problems(sheet: Sheet, base: Sheet | None = None) -> list[str]:
    """What is musically impossible: a bar that does not add up, a tie to nothing, times that run back. Bars that are in
    `base` already are left alone: the converter may have written them so."""
    known = {(b.beats, b.time) for b in base.bars} if base else set()
    times = [b.at for b in base.bars] if base else []
    had = set(zip(times, times[1:], strict=False))  # the converter can also time a bar before the last one
    out = []
    sounded: set[int] = set()
    last = None
    for i, b in enumerate(sheet.bars, 1):
        new = (b.beats, b.time) not in known
        have, want = sum((x.length for x in b.beats), Fraction(0)), Fraction(*b.time)
        if new and have != want:
            out.append(f"bar {i}: {_in(have, b.time)} of {b.time[0]}/{b.time[1]}")
        for x in b.beats:
            for n in x.notes:
                if new and "t" in n.flags and n.string not in sounded:
                    out.append(f"bar {i}: a tie on string {n.string} with no note before it")
                sounded.add(n.string)
        if b.at is not None:
            if last is not None and b.at <= last and (last, b.at) not in had:
                out.append(f"bar {i}: starts at {b.at} s, not after the bars before it")
            last = b.at
    if sheet.video and any(b.opens or b.plays or b.alt for b in sheet.bars):
        out.append("a tab with a video cannot have repeats: write them out, the video plays straight through")
    if sheet.video and all(b.at is None for b in sheet.bars):
        out.append("a tab with a video needs at least one bar time (1 @3.82: ...)")
    return out


def _in(length: Fraction, time: tuple[int, int]) -> str:
    n = length * time[1]
    return f"{n if n.denominator == 1 else round(float(n), 3)}/{time[1]}"


# ── sheet to text ──────────────────────────────────────────────────────────────


def _note_text(n: Note, ring: bool) -> str:
    flags = n.flags
    if ring and n.fret != "x":
        flags = flags.replace("r", "") if "r" in flags else flags + "-"
    grace = f"({n.grace[0]}{n.grace[1]})" if n.grace else ""
    return f"{n.string}/{grace}{n.fret}{flags}"


def _beat_text(b: Beat, ring: bool) -> str:
    tup = "" if b.tuplet == (1, 1) else "t" if b.tuplet == (3, 2) else f"({b.tuplet[0]}:{b.tuplet[1]})"
    notes = "+".join(_note_text(n, ring) for n in b.notes) or "r"
    stroke = next((k for k, v in STROKES.items() if v == b.stroke), "")
    return f"{b.value}{'.' if b.dotted else ''}{tup}={notes}{stroke}" + (f'"{b.chord}"' if b.chord else "")


def _at(t: float | None) -> str:
    return "" if t is None else f" @{round(t, 3)}"


def dump(sheet: Sheet) -> str:
    sounding = [n for b in sheet.bars for x in b.beats for n in x.notes if n.fret != "x"]
    ring = 2 * sum("r" in n.flags for n in sounding) > len(sounding)
    out = [f"title: {sheet.title}", f"artist: {sheet.artist}", f"tempo: {sheet.tempo}", f"capo: {sheet.capo}"]
    if sheet.tuning != STANDARD:
        out.append(f"tuning: {' '.join(map(str, sheet.tuning))}")
    if ring:
        out.append("ring: yes")
    if sheet.video:
        out.append(f"video: {sheet.video}")
    if sheet.base:
        out.append(f"base: {sheet.base}")
    out.append("")
    time = None
    for i, b in enumerate(sheet.bars, 1):
        if b.time != time:
            time = b.time
            out.append(f"time: {time[0]}/{time[1]}")
        if b.section:
            out.append(f"[{b.section}]")
        toks = ["|:"] * b.opens + [f"alt={b.alt}"] * bool(b.alt) + [_beat_text(x, ring) for x in b.beats]
        if b.plays:
            toks.append(":|" if b.plays == 2 else f":|x{b.plays}")
        if b.unsure:
            toks.append(f"?{b.unsure}")
        out.append(f"{i}{_at(b.at)}: {' '.join(toks)}")
    return "\n".join(out) + "\n"


# ── a Guitar Pro song to a sheet ───────────────────────────────────────────────


def _read_note(n) -> Note:
    e = n.effect
    top = max((p.value for p in e.bend.points), default=0) if e.bend else 0
    on = {
        "h": e.hammer,
        "s": bool(e.slides),
        "t": n.type == gp.NoteType.tie,
        "r": e.letRing,
        "m": e.palmMute,
        "g": e.ghostNote,
        "*": e.harmonic is not None,
        "~": e.vibrato,
        "!": e.staccato,
        "b": 1 <= top <= 2,  # in quarter tones
        "B": top > 2,
    }
    g = e.grace
    move = {gp.GraceEffectTransition.hammer: "h", gp.GraceEffectTransition.slide: "s"}
    return Note(
        n.string,
        "x" if n.type == gp.NoteType.dead else n.value,
        "".join(sorted(k for k, v in on.items() if v)),
        None if g is None else ("x" if g.isDead else g.fret, move.get(g.transition, "")),
    )


def _read_beat(b) -> Beat:
    st = b.effect.stroke
    stroke = None
    if st is not None and st.direction != gp.BeatStrokeDirection.none:
        stroke = "arpeggio" if st.value and st.value <= 16 else "up" if st.direction == gp.BeatStrokeDirection.up else "down"
    d = b.duration
    notes = tuple(sorted((_read_note(n) for n in b.notes), key=lambda n: n.string))
    chord = str(b.text).replace('"', "'").strip() if b.text else ""
    return Beat(d.value, d.isDotted, (d.tuplet.enters, d.tuplet.times), notes, stroke if notes else None, chord or None)


def read(song, timing: dict | None = None, review: list | None = None) -> Sheet:
    track = song.tracks[0]
    starts = (timing or {}).get("measure_starts") or []
    why = {r["bar"]: ", ".join(r["reasons"]) for r in review or []}
    bars = []
    for i, m in enumerate(track.measures):
        h = m.header
        bars.append(
            Bar(
                tuple(_read_beat(b) for b in m.voices[0].beats),
                (h.timeSignature.numerator, h.timeSignature.denominator.value),
                h.marker.title if h.marker else None,
                h.isRepeatOpen,
                h.repeatClose + 1 if h.repeatClose > 0 else 0,
                h.repeatAlternative,
                starts[i] if i < len(starts) else None,
                why.get(i),
            )
        )
    tuning = tuple(s.value for s in sorted(track.strings, key=lambda s: -s.number))
    return Sheet(bars, song.title, song.artist, int(song.tempo), track.offset or 0, tuning, (timing or {}).get("video"))


# ── a sheet to a Guitar Pro song ───────────────────────────────────────────────


def _fit(t: str) -> str:
    return t.encode("cp1252", "ignore").decode("cp1252")  # GP5 keeps text in an 8-bit code page


def _write_note(beat, n: Note):
    dead = n.fret == "x"
    kind = gp.NoteType.dead if dead else gp.NoteType.tie if "t" in n.flags else gp.NoteType.normal
    note = gp.Note(beat, string=n.string, value=0 if dead else n.fret, type=kind)
    e = note.effect
    e.hammer, e.letRing, e.palmMute = "h" in n.flags, "r" in n.flags, "m" in n.flags
    e.ghostNote, e.vibrato, e.staccato = "g" in n.flags, "~" in n.flags, "!" in n.flags
    if "s" in n.flags:
        e.slides = [gp.SlideType.legatoSlideTo]
    if "*" in n.flags:
        e.harmonic = gp.NaturalHarmonic()
    st = 4 if "B" in n.flags else 2 if "b" in n.flags else 0  # quarter tones
    if st:
        e.bend = gp.BendEffect(type=gp.BendType.bend, value=25 * st, points=[gp.BendPoint(0, 0), gp.BendPoint(6, st), gp.BendPoint(12, st)])
    if n.grace:
        fret, move = n.grace
        t = gp.GraceEffectTransition
        e.grace = gp.GraceEffect(
            fret=0 if fret == "x" else fret,
            duration=32,
            isDead=fret == "x",
            transition=t.hammer if move == "h" else t.slide if move == "s" else t.none,
        )
    return note


def _write_beats(voice, beats: tuple[Beat, ...]) -> None:
    for b in beats:
        beat = gp.Beat(
            voice,
            duration=gp.Duration(value=b.value, isDotted=b.dotted, tuplet=gp.Tuplet(*b.tuplet)),
            status=gp.BeatStatus.normal if b.notes else gp.BeatStatus.rest,
        )
        beat.notes = [_write_note(beat, n) for n in b.notes]
        if b.stroke:
            d = gp.BeatStrokeDirection
            beat.effect.stroke = gp.BeatStroke(direction=d.up if b.stroke == "up" else d.down, value=16 if b.stroke == "arpeggio" else 64)
        beat.text = _fit(b.chord) if b.chord else None
        voice.beats.append(beat)


def build(sheet: Sheet, onto=None):
    """The sheet as a song. With `onto` (the song the sheet was read from), only the bars whose beats changed are
    written anew; the others keep everything they had, also what a sheet does not show."""
    song = onto or gp.Song()
    old = read(onto) if onto else Sheet([])
    if len(song.tracks) > 1:
        raise SheetError("the tab has more than one track")
    track = song.tracks[0]
    had = list(track.measures) if onto else []
    if not onto:
        track.name = "Acoustic Guitar"
        track.channel.instrument = 25  # steel
    song.title, song.artist, song.tempo = _fit(sheet.title), _fit(sheet.artist), sheet.tempo
    track.offset = sheet.capo
    track.strings = [gp.GuitarString(i + 1, v) for i, v in enumerate(reversed(sheet.tuning))]

    key = lambda b: (b.beats, b.time)  # noqa: E731
    kept = {}
    for tag, a1, a2, b1, _ in SequenceMatcher(None, [*map(key, old.bars)], [*map(key, sheet.bars)], autojunk=False).get_opcodes():
        if tag == "equal":
            kept |= {b1 + k: a1 + k for k in range(a2 - a1)}

    song.measureHeaders, track.measures = [], []
    start = gp.Duration.quarterTime
    for i, b in enumerate(sheet.bars):
        m = had[kept[i]] if i in kept else None
        h = m.header if m else gp.MeasureHeader()
        h.number, h.start = i + 1, start
        if m is None:
            h.timeSignature = gp.TimeSignature(numerator=b.time[0], denominator=gp.Duration(value=b.time[1]))
            near = had[min(i, len(had) - 1)].header if had else None
            if near:  # a new bar in an existing tab: the key and the swing go on
                h.keySignature, h.tripletFeel = near.keySignature, near.tripletFeel
            m = gp.Measure(track, h)
            _write_beats(m.voices[0], b.beats)
        if (h.marker.title if h.marker else None) != b.section:
            h.marker = gp.Marker(title=_fit(b.section)) if b.section else None
        h.isRepeatOpen, h.repeatClose, h.repeatAlternative = b.opens, b.plays - 1 if b.plays else -1, b.alt
        song.measureHeaders.append(h)
        track.measures.append(m)
        start += int(Fraction(*b.time) * 4 * gp.Duration.quarterTime)
    return song


def changed(old: Sheet, new: Sheet) -> list[str]:
    """What an edit does, in words: "bar 12 changed", "bars 5-6 added"."""
    key = lambda b: replace(b, at=None, unsure=None)  # noqa: E731
    span = lambda a, b: f"bar {a + 1}" if b - a == 1 else f"bars {a + 1}-{b}"  # noqa: E731
    out = []
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, [*map(key, old.bars)], [*map(key, new.bars)], autojunk=False).get_opcodes():
        if tag == "replace":
            out.append(f"{span(a1, a2)} changed" + (f" (now {span(b1, b2)})" if (a1, a2) != (b1, b2) else ""))
        elif tag == "delete":
            out.append(f"{span(a1, a2)} removed")
        elif tag == "insert":
            out.append(f"{span(b1, b2)} added")
    for name in ("title", "artist", "tempo", "capo", "tuning"):
        if getattr(old, name) != getattr(new, name):
            out.append(f"{name}: {getattr(old, name)} -> {getattr(new, name)}")
    return out


# ── the video ──────────────────────────────────────────────────────────────────


def timing(sheet: Sheet, before: dict | None = None) -> dict | None:
    """When every bar starts in the video: the times in the sheet, and between and around them by the bars' lengths."""
    if not sheet.video:
        return None
    pos = [Fraction(0)]
    for b in sheet.bars:
        pos.append(pos[-1] + Fraction(*b.time) * 4)  # in quarter notes
    known = [(i, b.at) for i, b in enumerate(sheet.bars) if b.at is not None]
    quarter = 60 / sheet.tempo
    starts = []
    for i in range(len(sheet.bars)):
        prev = max((k for k in known if k[0] <= i), default=None)
        nxt = min((k for k in known if k[0] > i), default=None)
        if prev and nxt:
            f = float((pos[i] - pos[prev[0]]) / (pos[nxt[0]] - pos[prev[0]]))
            starts.append(prev[1] + f * (nxt[1] - prev[1]))
        else:
            near = prev or nxt
            pace = float((known[-1][1] - known[0][1]) / float(pos[known[-1][0]] - pos[known[0][0]])) if len(known) > 1 else quarter
            starts.append(near[1] + float(pos[i] - pos[near[0]]) * pace)
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    return {
        **(before or {"overlay_top": 1.0}),  # no tab in the picture: show the whole video
        "video": sheet.video,
        "measure_starts": [round(max(t, 0.0), 3) for t in starts],
        "measure_seconds": round(statistics.median(gaps), 4) if gaps else round(float(pos[1]) * quarter, 4),
    }


def review(sheet: Sheet) -> list[dict]:
    return [{"bar": i, "reasons": [r.strip() for r in b.unsure.split(",")]} for i, b in enumerate(sheet.bars) if b.unsure]
