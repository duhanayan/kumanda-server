// Fixed histogram buckets shared by every client. Devices count values per bucket; the Worker adds the counts, so
// percentiles across many devices stay exact to the bucket (an average of per-device p95s would not be).
// Changing a boundary means a new schema version.

export const BUCKETS = 11;

/** Frame build / raster time, milliseconds: upper bound of each bucket (the last one is open). */
export const FRAME_BOUNDS = [4, 8, 12, 16.7, 20, 25, 33.4, 50, 100, 250, Infinity];

/** Request latency, milliseconds. */
export const LATENCY_BOUNDS = [10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, Infinity];

export function bucketOf(value: number, bounds: number[]): number {
  for (let i = 0; i < bounds.length; i++) if (value <= bounds[i]) return i;
  return bounds.length - 1;
}

/** Percentile (0..100) from bucket counts, linearly interpolated inside the bucket. Open last bucket → its
 * lower bound (reported as "> x"). Returns null for an empty histogram. */
export function percentile(counts: number[], bounds: number[], p: number): number | null {
  const total = counts.reduce((a, b) => a + b, 0);
  if (total <= 0) return null;
  const rank = (p / 100) * total;
  let seen = 0;
  for (let i = 0; i < counts.length; i++) {
    const c = counts[i];
    if (c > 0 && seen + c >= rank) {
      const lo = i === 0 ? 0 : bounds[i - 1];
      const hi = bounds[i];
      if (!Number.isFinite(hi)) return lo;
      return Math.round((lo + ((rank - seen) / c) * (hi - lo)) * 10) / 10;
    }
    seen += c;
  }
  return bounds[bounds.length - 2];
}
