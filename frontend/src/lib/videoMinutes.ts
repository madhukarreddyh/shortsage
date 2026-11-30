/** Whole processing minutes a video will use, from its duration in
 * seconds (one minute of video = one processing minute, rounded
 * up). Pure function — no React, no browser — so it can be unit
 * tested in plain Node.
 *
 * The duration comes from the browser video element as a FLOAT, and
 * encoders almost never write an exact whole number of seconds — a
 * "1:00" file is really 60.04s or 60.1s. Ceil-ing the raw float
 * would call that 2 minutes, while the server charges the float
 * (backend/app/usage_limits.py: minutes = round(duration_sec / 60,
 * 2), so 60.04s = 1.0 minutes). The estimate must agree with the
 * charge, so round to the nearest whole second FIRST: a 60.04s
 * video is 1 minute, a 61s video is 2 (genuinely over a minute),
 * a 59s video is 1. A null duration means "unknown", not 0. */
export function estimateVideoMinutes(durationSec: number | null): number | null {
  if (durationSec == null) return null;
  return Math.max(1, Math.ceil(Math.round(durationSec) / 60));
}
