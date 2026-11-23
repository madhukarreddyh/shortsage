import { redirect } from 'next/navigation';

// The captions admin lives at /handrika/captions/languages (language
// management). The bare /handrika/captions URL used to 404 — redirect to
// the real page instead (QA fix 2026-11-21).
export default function AdminCaptionsIndex() {
  redirect('/handrika/captions/languages');
}
