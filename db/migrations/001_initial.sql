-- ShortSage — 001_initial.sql
-- Initial schema. Run in the Supabase SQL editor (project mtuudpwyuwvcoxafjdqm).
-- Safe to re-run: every object uses IF NOT EXISTS / CREATE OR REPLACE /
-- DROP POLICY IF EXISTS. No data is deleted.
--
-- Row Level Security is ON for every table. Users can only read/write
-- their own rows (auth.uid() = user_id, or id = auth.uid() on profiles).
-- The service_role key bypasses RLS automatically (Supabase default),
-- so only the backend (never the browser) uses the service key.

-- ---------------------------------------------------------------------------
-- profiles: one row per auth.users id. country is set ONCE at signup and is
-- locked afterwards (only an admin changes it, audit-logged in the app).
-- ---------------------------------------------------------------------------
create table if not exists public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  email text not null,
  name text,
  country char(2),
  currency text not null default 'USD' check (currency in ('INR', 'USD')),
  plan_slug text not null default 'starter',
  device_id text,
  referral_code text unique,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists profiles_email_idx on public.profiles (email);
create index if not exists profiles_plan_idx on public.profiles (plan_slug);
create index if not exists profiles_device_idx on public.profiles (device_id);

alter table public.profiles enable row level security;
drop policy if exists "profiles_select_own" on public.profiles;
create policy "profiles_select_own" on public.profiles
  for select using (auth.uid() = id);
drop policy if exists "profiles_update_own" on public.profiles;
create policy "profiles_update_own" on public.profiles
  for update using (auth.uid() = id) with check (auth.uid() = id);
drop policy if exists "profiles_insert_own" on public.profiles;
create policy "profiles_insert_own" on public.profiles
  for insert with check (auth.uid() = id);

-- Auto-create a profile row when a user signs up (runs as the function
-- owner, so it bypasses RLS by design). Country/currency are filled in
-- by the backend at signup; NULL country here means "not set yet".
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  insert into public.profiles (id, email, name, plan_slug)
  values (
    new.id,
    new.email,
    coalesce(new.raw_user_meta_data ->> 'name', new.raw_user_meta_data ->> 'full_name'),
    'starter'
  )
  on conflict (id) do nothing;
  return new;
end;
$$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- ---------------------------------------------------------------------------
-- projects: a user's source-video project. retention_days NULL = Permanent.
-- ratio defaults to 9:16 (Shorts / Reels).
-- ---------------------------------------------------------------------------
create table if not exists public.projects (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  name text not null,
  plan_slug text not null default 'starter',
  original_filename text,
  storage_path text,
  duration_sec numeric,
  status text not null default 'created'
    check (status in ('created', 'uploading', 'processing', 'ready', 'failed')),
  retention_days integer check (retention_days is null or retention_days > 0),
  expires_at timestamptz,
  ratio text not null default '9:16'
    check (ratio in ('9:16', '16:9', '1:1', '4:5')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists projects_user_idx on public.projects (user_id);
create index if not exists projects_status_idx on public.projects (status);
create index if not exists projects_expires_idx on public.projects (expires_at)
  where expires_at is not null;

alter table public.projects enable row level security;
drop policy if exists "projects_all_own" on public.projects;
create policy "projects_all_own" on public.projects
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------------------------------------------------------------------------
-- clips: a rendered clip belonging to a project. watermark_on mirrors the
-- plan at render time; forensic_code is the invisible per-clip code.
-- ---------------------------------------------------------------------------
create table if not exists public.clips (
  id uuid primary key default gen_random_uuid(),
  project_id uuid not null references public.projects (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  ratio text not null default '9:16'
    check (ratio in ('9:16', '16:9', '1:1', '4:5')),
  language text not null default 'en',
  watermark_on boolean not null default true,
  forensic_code text,
  storage_path text,
  srt_path text,
  status text not null default 'queued'
    check (status in ('queued', 'rendering', 'ready', 'failed')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists clips_project_idx on public.clips (project_id);
create index if not exists clips_user_idx on public.clips (user_id);
create index if not exists clips_status_idx on public.clips (status);

alter table public.clips enable row level security;
drop policy if exists "clips_all_own" on public.clips;
create policy "clips_all_own" on public.clips
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------------------------------------------------------------------------
-- processing_jobs: the job table is the source of truth for live progress.
-- percent only ever moves when the worker reports a real stage.
-- ---------------------------------------------------------------------------
create table if not exists public.processing_jobs (
  id uuid primary key default gen_random_uuid(),
  project_id uuid not null references public.projects (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  stage text not null default 'queued'
    check (stage in ('queued', 'uploading', 'validating', 'extracting_audio',
                     'transcribing', 'analysing', 'rendering', 'subtitles',
                     'finalising', 'done', 'failed', 'cancelled')),
  percent numeric not null default 0 check (percent >= 0 and percent <= 100),
  message text,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists jobs_project_idx on public.processing_jobs (project_id);
create index if not exists jobs_user_idx on public.processing_jobs (user_id);
create index if not exists jobs_stage_idx on public.processing_jobs (stage);

alter table public.processing_jobs enable row level security;
drop policy if exists "jobs_all_own" on public.processing_jobs;
create policy "jobs_all_own" on public.processing_jobs
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------------------------------------------------------------------------
-- referral_records: one row per referral. Reward is paid only after the
-- referee verifies their email (status pending_verification -> rewarded).
-- ---------------------------------------------------------------------------
create table if not exists public.referral_records (
  id uuid primary key default gen_random_uuid(),
  referrer_id uuid not null references auth.users (id) on delete cascade,
  referee_id uuid references auth.users (id) on delete set null,
  referee_email text not null,
  code text not null,
  status text not null default 'pending_verification'
    check (status in ('pending_verification', 'rewarded', 'disabled')),
  upgrade_bonus_paid boolean not null default false,
  created_at timestamptz not null default now(),
  rewarded_at timestamptz
);
create index if not exists referrals_referrer_idx on public.referral_records (referrer_id);
create index if not exists referrals_referee_idx on public.referral_records (referee_id);
create index if not exists referrals_code_idx on public.referral_records (code);

alter table public.referral_records enable row level security;
drop policy if exists "referrals_select_own" on public.referral_records;
create policy "referrals_select_own" on public.referral_records
  for select using (auth.uid() = referrer_id or auth.uid() = referee_id);
drop policy if exists "referrals_insert_referrer" on public.referral_records;
create policy "referrals_insert_referrer" on public.referral_records
  for insert with check (auth.uid() = referrer_id);

-- ---------------------------------------------------------------------------
-- device_bindings: one account per device. device_id is a random UUID the
-- browser stores; only a truncated hash of the user agent is kept, never
-- the full agent string and never an IP address.
-- ---------------------------------------------------------------------------
create table if not exists public.device_bindings (
  device_id text primary key,
  user_id uuid not null references auth.users (id) on delete cascade,
  user_agent_hash text,
  bound_at timestamptz not null default now()
);
create index if not exists devices_user_idx on public.device_bindings (user_id);

alter table public.device_bindings enable row level security;
drop policy if exists "devices_all_own" on public.device_bindings;
create policy "devices_all_own" on public.device_bindings
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------------------------------------------------------------------------
-- caption_tracks: subtitle text for one clip in one language. The language
-- must be one of the admin-enabled caption languages (enforced in the API);
-- the burned-in render uses that language's own font, never a guess.
-- ---------------------------------------------------------------------------
create table if not exists public.caption_tracks (
  id uuid primary key default gen_random_uuid(),
  clip_id uuid not null references public.clips (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  language text not null,
  text text not null,
  created_at timestamptz not null default now()
);
create index if not exists captions_clip_idx on public.caption_tracks (clip_id);
create index if not exists captions_user_idx on public.caption_tracks (user_id);

alter table public.caption_tracks enable row level security;
drop policy if exists "captions_all_own" on public.caption_tracks;
create policy "captions_all_own" on public.caption_tracks
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------------------------------------------------------------------------
-- admin_settings: key/value store for admin-editable config that lives in
-- the database (rate-limit overrides, referral settings, maintenance
-- message). Only the service role may read/write it — there is no
-- user-facing policy, so authenticated users get nothing.
-- ---------------------------------------------------------------------------
create table if not exists public.admin_settings (
  key text primary key,
  value jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);
alter table public.admin_settings enable row level security;
-- No policies: with RLS on and no policy, every non-service-role
-- request is denied. The backend service key bypasses RLS.
