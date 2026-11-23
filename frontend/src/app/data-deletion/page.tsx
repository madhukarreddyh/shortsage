import { pageMeta } from '@/lib/seo';
export const metadata = pageMeta({ title: 'Data Deletion | ShortSage', description: 'How to delete your ShortSage account and data: what is deleted, what happens to connected accounts, and how long it takes.', path: '/data-deletion' });
export default function DataDeletion() {
  return (<div className="mx-auto max-w-3xl px-4 py-14 prose prose-invert"><h1 className="text-3xl font-bold">Data Deletion</h1>
  <p className="mt-2 text-sm text-gray-400">Last updated: 22 November 2026</p>
  <p className="mt-4 text-gray-300">In plain words: <strong>your data is yours, and you can delete it.</strong> This page explains how to delete a project, disconnect a social account, or delete your whole account — and what happens to each.</p>

  <h2 className="mt-8 text-xl font-semibold">Delete a project</h2>
  <p className="text-gray-300">Deleting a project from your dashboard deletes its source video, generated clips, subtitles, and transcript immediately. This cannot be undone — download any clips you want to keep first.</p>

  <h2 className="mt-8 text-xl font-semibold">Disconnect a social account</h2>
  <p className="text-gray-300">You can disconnect a connected YouTube, Instagram, Facebook, or TikTok account from your dashboard at any time. Disconnecting deletes the stored access token immediately, and ShortSage can no longer upload to that account. Clips you already published stay live on that platform — delete or change them there if you change your mind.</p>

  <h2 className="mt-8 text-xl font-semibold">Delete your account</h2>
  <p className="text-gray-300">You can request account deletion from Settings. Deletion schedules removal of your profile, projects, source files, generated clips, transcripts, and connected-account tokens within 7 days. Your referral record is removed with your profile, and any unclaimed referral rewards are lost.</p>

  <h2 className="mt-8 text-xl font-semibold">What is deleted</h2>
  <ul className="list-disc pl-5 text-gray-300">
    <li>Your profile: name, email, password hash, plan, and country.</li>
    <li>Your projects: source videos, generated clips, subtitles, and transcripts.</li>
    <li>Your processing history: minutes used, clips created, and job records.</li>
    <li>Your connected accounts: the account names and the stored access tokens.</li>
    <li>Your device binding, so the device can be used with a different account afterwards.</li>
  </ul>

  <h2 className="mt-8 text-xl font-semibold">What may remain for a while</h2>
  <p className="text-gray-300">Backups may retain copies of deleted data for a limited period after deletion; we do not promise instant deletion from backups, and backup copies are not used for anything else. We may also keep a minimal record where the law requires it — for example, payment records held by the payment gateway, which ShortSage does not control.</p>

  <h2 className="mt-8 text-xl font-semibold">Before you delete</h2>
  <p className="text-gray-300">Download your clips first — deletion cannot be undone. If you only want a break, you can simply stop using the service; your files are deleted automatically after your plan&apos;s retention period anyway. If you cannot delete your account yourself, contact us via the <a className="text-violet-300 underline" href="/contact">contact page</a> from your account email and we will help.</p>

  <h2 className="mt-8 text-xl font-semibold">Contact</h2>
  <p className="text-gray-300">Questions about deleting your data: use the <a className="text-violet-300 underline" href="/contact">contact page</a>.</p></div>);
}
