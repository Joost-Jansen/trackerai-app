# tabstealth: tabs added and edited from a chat

**Why:** some songs cannot be converted: the video shows no tab, a layout the converter cannot read, or the source is a
PDF or a set of screenshots. An agent in a chat can read those. This gives it a checked way into the library.

**Goals:** add a song from a link, screenshots, a PDF or a Guitar Pro file; change bars on request; every change can be
undone in the app; a tab made for a video follows that video. Upload a Guitar Pro file in the app itself.

**Not in it:** a chat inside tabstealth (needs a paid API key), writing to the hosted database, Guitar Pro 6-8 files.

**Approaches:**
- A tool plus a skill, used from the existing chat (chosen): no running costs, and the agent can look at images.
- A chat box in the app: nicer to reach, but an API key, streaming and tool use to build and pay for.
- Only the editor in the app: exists already, and is slow for a whole song.

**How:**
- `tabreader/sheet.py`: a tab as plain text (a "sheet"), one line per bar, and back to a `.gp5`. An edit replaces only
  the bars that changed, so what a sheet does not show (dynamics, a trill) stays in the others.
- `tabreader/gpfile.py`: reads a Guitar Pro 3-5 file and keeps its first six-string guitar.
- `library.py`: the command line on the local library: `list`, `check`, `preview`, `add`, `pull`, `push`, `convert`.
  It refuses a database that is not on this computer, and a push when the tab changed since the pull.
- `POST /api/library/gp` and a "Guitar Pro" choice in the library's add card.

**Limits:** a tab with a video is written out without repeats (the video plays straight through). Undo restores the tab,
not the bar times: after undoing an added or removed bar the video sync of the bars behind it is off.
