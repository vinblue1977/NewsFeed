import { describe, expect, it } from 'vitest';
import { MAX_ALERTS, formatAlerts, parseAlertText, readAlerts } from './alerts';

describe('parseAlertText', () => {
  it('reads one rule per line in several spellings', () => {
    const { alerts, error } = parseAlertText('^vix > 30\nNVDA<100\n aapl  above 250.5 \n\nTSLA <= 90\nMSFT >= 500');
    expect(error).toBe('');
    expect(alerts).toEqual([
      { symbol: '^VIX', dir: 'above', level: 30 },
      { symbol: 'NVDA', dir: 'below', level: 100 },
      { symbol: 'AAPL', dir: 'above', level: 250.5 },
      { symbol: 'TSLA', dir: 'below', level: 90 },
      { symbol: 'MSFT', dir: 'above', level: 500 },
    ]);
  });
  it('drops an exact duplicate and accepts an empty list', () => {
    expect(parseAlertText('NVDA < 100\nnvda below 100').alerts).toHaveLength(1);
    expect(parseAlertText('  \n')).toEqual({ alerts: [], error: '' });
  });
  it('names the first bad line and returns nothing', () => {
    for (const bad of ['NVDA', 'NVDA < ', 'NVDA < abc', 'NVDA < 0', '< 30', 'NVDA = 30', 'has space > 3', 'NVDA < -5']) {
      const r = parseAlertText(`^VIX > 30\n${bad}`);
      expect(r.alerts).toEqual([]);
      expect(r.error).toContain(bad.slice(0, 10));
    }
  });
  it('allows at most MAX_ALERTS', () => {
    const many = Array.from({ length: MAX_ALERTS + 1 }, (_, i) => `S${i} > 1`).join('\n');
    expect(parseAlertText(many).error).toContain(String(MAX_ALERTS));
    expect(parseAlertText(many.split('\n').slice(0, MAX_ALERTS).join('\n')).alerts).toHaveLength(MAX_ALERTS);
  });
});

describe('formatAlerts and readAlerts', () => {
  const alerts = [{ symbol: '^VIX', dir: 'above' as const, level: 30 }, { symbol: 'NVDA', dir: 'below' as const, level: 99.5 }];
  it('round-trips through the editor text', () => {
    expect(formatAlerts(alerts)).toBe('^VIX > 30\nNVDA < 99.5');
    expect(parseAlertText(formatAlerts(alerts)).alerts).toEqual(alerts);
  });
  it('accepts the server list and rejects anything else', () => {
    expect(readAlerts(alerts)).toEqual(alerts);
    expect(readAlerts([])).toEqual([]);
    for (const bad of [undefined, 'x', [1], [{ symbol: 'A', dir: 'up', level: 1 }], [{ symbol: 'A', dir: 'above', level: '1' }], [{ symbol: 'A', dir: 'above', level: 0 }], [{ dir: 'above', level: 1 }]]) {
      expect(readAlerts(bad)).toBeUndefined();
    }
  });
});
