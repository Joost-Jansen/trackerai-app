"""A Guitar Pro file from elsewhere, made fit for the library: one six-string guitar track, stored as .gp5."""

import io

import guitarpro as gp


class GpError(ValueError):
    """The file cannot be used; the message says why."""


def load(data: bytes, track: int | None = None):
    """The song with one track: `track` (from 1), or else the first six-string guitar. The player, the text tab and
    the editor all work on a single guitar."""
    if data[:4] in (b"PK\x03\x04", b"BCFZ", b"BCFS"):
        raise GpError("a Guitar Pro 6, 7 or 8 file: export it as Guitar Pro 5 (.gp5) first")
    try:
        song = gp.parse(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001 - the parser raises all sorts on a file that is not Guitar Pro
        raise GpError("not a Guitar Pro 3, 4 or 5 file") from e
    if track is not None and not 1 <= track <= len(song.tracks):
        raise GpError(f"the file has {len(song.tracks)} tracks")
    choice = song.tracks if track is None else [song.tracks[track - 1]]
    guitar = next((t for t in choice if len(t.strings) == 6 and not t.isPercussionTrack), None)
    if guitar is None or not guitar.measures:
        raise GpError("no six-string guitar track in this file")
    guitar.number = 1
    song.tracks = [guitar]
    return song


def dump(song) -> bytes:
    out = io.BytesIO()
    gp.write(song, out, version=(5, 1, 0))
    return out.getvalue()


def facts(song) -> dict:
    """The columns the library shows."""
    ts = song.measureHeaders[0].timeSignature
    return {
        "measures": len(song.measureHeaders),
        "tempo": int(song.tempo),
        "time_signature": f"{ts.numerator}/{ts.denominator.value}",
        "capo": song.tracks[0].offset or 0,
    }
