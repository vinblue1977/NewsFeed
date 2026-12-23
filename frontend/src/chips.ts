/** Where a chip row has to be scrolled for its selected chip to be fully on screen, `margin` in from the edge. `left` is the
 * chip's left edge measured from the row's visible left edge. A chip already in view leaves the row where it is. */
export function chipScrollLeft(row: { scrollLeft: number; width: number }, chip: { left: number; width: number }, margin = 16): number {
  const past = chip.left + chip.width + margin - row.width;  // how far the chip runs off the right
  const short = chip.left - margin;  // negative: how far it runs off the left
  if (short < 0) return Math.max(0, row.scrollLeft + short);
  return past > 0 ? row.scrollLeft + Math.min(past, short) : row.scrollLeft;
}
