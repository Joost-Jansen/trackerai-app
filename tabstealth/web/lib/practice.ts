// Practising: a bar range to loop, a speed trainer that speeds up every pass, and beat positions for the metronome.
// Bars are alphaTab master bars ({ start, duration } in MIDI ticks, 960 per quarter); bar numbers are 1-based.

import type { BarTicks } from "./sync.ts";
import { VIDEO_STEP, videoRate } from "./sync.ts";

export type Practice = {
  loop: boolean;
  from: number; // first bar, 1-based
  to: number; // last bar, inclusive
  trainer: boolean;
  start: number; // trainer start speed, 0.25-1.5
  step: number; // added per pass
  target: number; // trainer stops here
  countIn: boolean;
  metronome: boolean;
};

export const DEFAULT_PRACTICE: Practice = {
  loop: false,
  from: 1,
  to: 4,
  trainer: false,
  start: 0.6,
  step: 0.05,
  target: 1,
  countIn: false,
  metronome: false,
};

/** A bar number from what was typed (digits only), within the song; null while the field is empty. */
export function typedBar(text: string, bars: number): number | null {
  const digits = text.replace(/\D/g, "");
  if (!digits) return null;
  return Math.min(Math.max(1, Number(digits)), Math.max(1, bars));
}

/** One bar as it sounds: `bar` is its index on the sheet. A repeated bar comes up once for every time it is played. */
export type PlayedBar = BarTicks & { bar: number };

/** The bars in playing order, from alphaTab's tickCache.masterBars: its positions count the repeats, the sheet's do not. */
export const playedBars = (list: { masterBar: { index: number }; start: number; end: number }[]): PlayedBar[] =>
  list.map((b) => ({ bar: b.masterBar.index, start: b.start, duration: b.end - b.start }));

/** The loop range in ticks, or null when the bars do not exist. With repeats: up to the first time `to` sounds, from
 * the last time `from` sounds before it, so a pass has every bar once. */
export function rangeTicks(bars: PlayedBar[], from: number, to: number): { startTick: number; endTick: number } | null {
  const count = bars.reduce((n, b) => Math.max(n, b.bar + 1), 0);
  const a = Math.max(1, Math.min(from, to));
  const b = Math.min(count, Math.max(from, to));
  if (a > count) return null;
  const firstFrom = bars.findIndex((x) => x.bar === a - 1);
  const last = bars.findIndex((x, i) => i >= firstFrom && x.bar === b - 1);
  if (firstFrom < 0 || last < 0) return null;
  let first = last;
  while (bars[first].bar !== a - 1) first--;
  return { startTick: bars[first].start, endTick: bars[last].start + bars[last].duration };
}

/** The speed for the next pass. The tab plays any speed; the video steps at least YouTube's 5%. */
export function nextSpeed(current: number, p: Practice, source: "video" | "tab"): number {
  if (source === "video") {
    const now = videoRate(current);
    const target = videoRate(p.target);
    if (now >= target) return now;
    return Math.min(target, videoRate(now + Math.max(p.step, VIDEO_STEP)));
  }
  return Math.round(Math.min(p.target, current + p.step) * 100) / 100;
}

/** The video's loop, every frame while it plays: at the end of the range jump back to its start. One pass per jump:
 * after a seek the player may report the old time for a while (longer while it loads), so the next jump waits until
 * the video has been back inside the loop. A jump that did not take is tried again after 1.5 s, without a pass. */
export function videoLoop(
  s: { armed: boolean; lastJump: number },
  time: number,
  end: number,
  now: number,
): { jump: boolean; pass: boolean } {
  if (time < end - 0.03) {
    s.armed = true;
    return { jump: false, pass: false };
  }
  if (!s.armed && now - s.lastJump < 1500) return { jump: false, pass: false };
  const pass = s.armed;
  s.armed = false;
  s.lastJump = now;
  return { jump: true, pass };
}

/** Where in the playing order `tick` is (the last bar for anything after the end). */
function playedAt(bars: PlayedBar[], tick: number): number {
  let lo = 0;
  let hi = bars.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (bars[mid].start <= tick) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** Index on the sheet of the bar that sounds at `tick`. */
export const barAt = (bars: PlayedBar[], tick: number): number => bars[playedAt(bars, tick)]?.bar ?? 0;

/** Which beat of which bar `tick` is in; `beatTicks` is the length of one beat (960 for a quarter). */
export function beatAt(bars: PlayedBar[], tick: number, beatTicks: number): { bar: number; beat: number } {
  const at = bars[playedAt(bars, tick)];
  return { bar: at.bar, beat: Math.max(0, Math.floor((tick - at.start) / beatTicks)) };
}
