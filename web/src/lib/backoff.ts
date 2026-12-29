/**
 * How long to wait after the nth failure in a row: twice as long each time, up to ``cap``. Half of it
 * is random, so that many open pages do not all come back in the same moment after an outage.
 */
export function backoff(failures: number, base: number, cap: number, random = Math.random): number {
  const most = Math.min(cap, base * 2 ** (Math.max(1, failures) - 1));
  return Math.round((most * (1 + random())) / 2);
}
