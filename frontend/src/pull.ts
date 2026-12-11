import { useEffect, useRef, useState } from 'preact/hooks';

/** Pull-to-refresh state machine: a pull counts when it starts at the very top of the page and is mostly downward. */
export const TRIGGER = 70;  // px of pull that starts a refresh
export const MAX_PULL = 110;  // the indicator stops following the finger here
export const RESISTANCE = 0.5;  // the finger moves twice as far as the indicator

/** The indicator distance for a finger that has moved `dy` down and `dx` sideways; 0 if this is not a pull. */
export function pullDistance(dy: number, dx: number): number {
  if (dy <= 0 || Math.abs(dx) > dy) return 0;  // upward or sideways: an ordinary scroll
  return Math.min(MAX_PULL, dy * RESISTANCE * 2);
}

export const shouldRefresh = (distance: number): boolean => distance >= TRIGGER;

export const MIN_SPIN_MS = 600;  // a quick answer still spins this long, so it does not flash
export const MAX_SPIN_MS = 10_000;  // a load that never answers stops the spinner here and counts as a failure
export const STATUS_MS = 2000;  // how long the line after a refresh stays

export const UPDATED = 'Updated just now';
export const NOTHING_NEW = 'No new stories';
export const PRICES_CURRENT = 'Prices up to date';
export const FAILED = "Couldn't refresh. Check your connection.";

/**
 * The line shown after a pull. `before` is the `generated` stamp on screen when the pull started; `after` is the one
 * the refresh brought back, or undefined when it failed (the last good data stays on screen).
 */
export function pullMessage(before: string | undefined, after: string | undefined, markets = false): string {
  if (after === undefined) return FAILED;
  if (after !== before) return UPDATED;
  return markets ? PRICES_CURRENT : NOTHING_NEW;
}

/** Waits for `work` at least `minMs` and at most `maxMs`; a rejection or the time limit gives FAILED. */
export function settle(work: Promise<string | undefined>, minMs = MIN_SPIN_MS, maxMs = MAX_SPIN_MS): Promise<string | undefined> {
  let limit: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<string>((resolve) => { limit = setTimeout(() => resolve(FAILED), maxMs); });
  const answer = Promise.race([work.catch(() => FAILED), timeout]).finally(() => clearTimeout(limit));
  const least = new Promise<void>((resolve) => { setTimeout(resolve, minMs); });
  return Promise.all([answer, least]).then(([message]) => message);
}

/**
 * Pull down at the top of the page to run `onRefresh`, which settles with the line to show when its loads finish
 * (undefined: no line). Returns how far the indicator is pulled, whether it is spinning, and that line for a moment.
 */
export function usePullToRefresh(enabled: boolean, onRefresh: () => Promise<string | undefined>): { distance: number; spinning: boolean; status: string | undefined } {
  const [distance, setDistance] = useState(0);
  const [spinning, setSpinning] = useState(false);
  const [status, setStatus] = useState<string | undefined>(undefined);
  const runs = useRef(0);  // a newer pull, or leaving the page, makes an older answer stale
  const start = useRef<{ x: number; y: number } | undefined>(undefined);
  const latest = useRef(onRefresh);
  latest.current = onRefresh;
  const last = useRef(0);
  const statusTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => { runs.current = -1; clearTimeout(statusTimer.current); }, []);
  useEffect(() => {
    if (!enabled) return;
    const down = (e: TouchEvent) => {
      const t = e.touches[0];
      start.current = window.scrollY <= 0 && t ? { x: t.clientX, y: t.clientY } : undefined;
    };
    const move = (e: TouchEvent) => {
      const t = e.touches[0];
      if (!start.current || !t || window.scrollY > 0) { start.current = undefined; setDistance(0); return; }
      last.current = pullDistance(t.clientY - start.current.y, t.clientX - start.current.x);
      setDistance(last.current);
    };
    const up = () => {
      const go = start.current !== undefined && shouldRefresh(last.current);
      start.current = undefined;
      last.current = 0;
      setDistance(0);
      if (!go) return;
      const run = ++runs.current;
      clearTimeout(statusTimer.current);
      setStatus(undefined);
      setSpinning(true);
      let work: Promise<string | undefined>;
      try { work = latest.current(); } catch { work = Promise.resolve(FAILED); }
      void settle(work).then((message) => {
        if (run !== runs.current) return;
        setSpinning(false);
        setStatus(message);
        statusTimer.current = window.setTimeout(() => setStatus(undefined), STATUS_MS);
      });
    };
    window.addEventListener('touchstart', down, { passive: true });
    window.addEventListener('touchmove', move, { passive: true });
    window.addEventListener('touchend', up, { passive: true });
    window.addEventListener('touchcancel', up, { passive: true });
    return () => {
      window.removeEventListener('touchstart', down);
      window.removeEventListener('touchmove', move);
      window.removeEventListener('touchend', up);
      window.removeEventListener('touchcancel', up);
    };
  }, [enabled]);
  return { distance, spinning, status };
}
