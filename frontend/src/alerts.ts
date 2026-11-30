/** Price alerts: a symbol, a direction and a level, edited one per line ("^VIX > 30", "NVDA < 100") and kept privately on the
 *  server next to the watchlist. The server checks them every 5 minutes while a market is open. */

export interface PriceAlert {
  symbol: string;
  dir: 'above' | 'below';
  level: number;
}

export const MAX_ALERTS = 10;
const LINE = /^([A-Za-z0-9^][A-Za-z0-9.^=_-]{0,14})\s*(>=|<=|>|<|above|below)\s*(\d+(?:\.\d+)?)$/i;

/** The rules typed in the editor, one per line. `error` names the first line that is not a rule (and then `alerts` is empty). */
export function parseAlertText(text: string): { alerts: PriceAlert[]; error: string } {
  const alerts: PriceAlert[] = [];
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    const m = LINE.exec(line);
    const level = m ? Number(m[3]) : 0;
    if (!m || !(level > 0)) return { alerts: [], error: `"${line.slice(0, 30)}" is not a rule. Write it like ^VIX > 30 or NVDA < 100.` };
    const op = (m[2] ?? '').toLowerCase();
    const dir = op.startsWith('>') || op === 'above' ? 'above' : 'below';
    const symbol = (m[1] ?? '').toUpperCase();
    if (!alerts.some((a) => a.symbol === symbol && a.dir === dir && a.level === level)) alerts.push({ symbol, dir, level });
  }
  if (alerts.length > MAX_ALERTS) return { alerts: [], error: `At most ${MAX_ALERTS} alerts.` };
  return { alerts, error: '' };
}

export const formatAlerts = (alerts: PriceAlert[]): string => alerts.map((a) => `${a.symbol} ${a.dir === 'above' ? '>' : '<'} ${a.level}`).join('\n');

/** The saved alerts from the server's answer, or undefined if it is not a list of rules. */
export function readAlerts(v: unknown): PriceAlert[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: PriceAlert[] = [];
  for (const item of v) {
    const o = (typeof item === 'object' && item !== null ? item : {}) as Record<string, unknown>;
    const { symbol, dir, level } = o;
    if (typeof symbol !== 'string' || (dir !== 'above' && dir !== 'below') || typeof level !== 'number' || !(level > 0)) return undefined;
    out.push({ symbol, dir, level });
  }
  return out;
}
