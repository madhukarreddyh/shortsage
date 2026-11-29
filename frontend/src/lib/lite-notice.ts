import type { TranscriptionQuality } from './api';

/** Upgrade notice shown when a FREE user picks ShortSage Lite.
 *  All plans include all languages, so the notice never claims
 *  Pro is the only way to transcribe in a language — it sells
 *  only what Pro actually adds over Lite: more accurate
 *  transcripts and faster results. It is non-blocking (Lite
 *  stays selected and usable) and dismissible. The CTA reuses
 *  the existing upgrade route (/dashboard/upgrade). */

export const LITE_UPGRADE_NOTICE_TITLE = 'Want more accurate, faster transcription?';
export const LITE_UPGRADE_NOTICE_BODY =
  'ShortSage Pro gives more accurate transcripts and faster results, in every language. ' +
  'You can keep using ShortSage Lite for this video — nothing is blocked.';
export const LITE_UPGRADE_NOTICE_CTA = 'See plans and upgrade';
export const LITE_UPGRADE_NOTICE_HREF = '/dashboard/upgrade';

/** Free accounts carry plan_slug 'starter' (the server-resolved
 *  value from /api/transcription-quality; 'starter' is also the
 *  fallback before that endpoint answers). */
export function isFreePlanSlug(planSlug: string | null | undefined): boolean {
  return (planSlug ?? 'starter') === 'starter';
}

export function shouldShowLiteUpgradeNotice(args: {
  /** Server-resolved plan slug ('starter' = free). */
  planSlug: string | null | undefined;
  /** The quality currently picked in the picker. */
  pickedQuality: TranscriptionQuality | null;
  /** True once the user has explicitly picked Lite in this session
   *  (so the notice never appears on page load from a default). */
  litePicked: boolean;
  /** True after the user dismisses the notice. */
  dismissed: boolean;
}): boolean {
  if (!isFreePlanSlug(args.planSlug)) return false;
  if (args.pickedQuality !== 'standard') return false;
  if (!args.litePicked) return false;
  if (args.dismissed) return false;
  return true;
}
