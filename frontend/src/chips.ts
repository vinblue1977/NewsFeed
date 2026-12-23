/** Where a chip row has to be scrolled for its selected chip to be fully on screen, `margin` in from the edge. `left` is the
 * chip's left edge measured from the row's visible left edge. A chip already in view leaves the row where it is. */
export function chipScrollLeft(row: { scrollLeft: number; width: number }, chip: { left: number; width: number }, margin = 16): number {
  const past = chip.left + chip.width + margin - row.width;  // how far the chip runs off the right
  const short = chip.left - margin;  // negative: how far it runs off the left
  if (short < 0) return Math.max(0, row.scrollLeft + short);
  return past > 0 ? row.scrollLeft + Math.min(past, short) : row.scrollLeft;
}

interface Box { getBoundingClientRect(): { left: number; width: number } }
interface Row extends Box { scrollLeft: number; readonly clientWidth: number; querySelector(selector: string): Box | null }

const positions = new Map<string, number>();  // by row label: Sports and Showbiz remount on every chip tap, which would start the row over

export function rememberRow(label: string, scrollLeft: number): void {
  positions.set(label, scrollLeft);
}

/** Call after every render. When the selected chip is not the one handled last time (`done`: the row just opened, the selection
 * changed, or its chip has only now appeared), put the row back where it was left and scroll only if that chip is out of view.
 * Anything else leaves the user's own scrolling alone. Returns the chip handled. */
export function revealSelected(row: Row, label: string, done: Box | null): Box | null {
  const chip = row.querySelector('button.on');
  if (!chip || chip === done) return done;
  row.scrollLeft = positions.get(label) ?? row.scrollLeft;
  const box = chip.getBoundingClientRect();
  row.scrollLeft = chipScrollLeft({ scrollLeft: row.scrollLeft, width: row.clientWidth }, { left: box.left - row.getBoundingClientRect().left, width: box.width });
  return chip;
}
