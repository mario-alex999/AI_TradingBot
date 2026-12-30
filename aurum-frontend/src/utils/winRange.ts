/**
 * 95% range for a win rate (Wilson score interval). With few trades a win rate can be far from the true one; the
 * range shows how far. Returns whole percentages, or null without trades.
 */
export function winRange(wins: number, trades: number, z = 1.96): { low: number; high: number } | null {
  if (!trades || trades <= 0) return null;
  const p = wins / trades;
  const centre = (p + (z * z) / (2 * trades)) / (1 + (z * z) / trades);
  const half = (z * Math.sqrt((p * (1 - p)) / trades + (z * z) / (4 * trades * trades))) / (1 + (z * z) / trades);
  return { low: Math.max(0, Math.round((centre - half) * 100)), high: Math.min(100, Math.round((centre + half) * 100)) };
}

/** "18–40%" for a win rate given as a percentage and its trade count, or null. */
export function winRangeLabel(winRatePct: number | null | undefined, trades: number | null | undefined): string | null {
  if (winRatePct == null || !trades) return null;
  const r = winRange(Math.round((winRatePct / 100) * trades), trades);
  return r ? `${r.low}–${r.high}%` : null;
}
