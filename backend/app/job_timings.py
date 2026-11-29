"""Job timing + benchmark reporting for ShortSage.

Records, per processing job, the measured wall-clock duration of
every pipeline stage — download/upload, ffprobe, audio extraction,
transcription (with model name and language), AI highlight
selection, each clip render (with resolution and clip length),
validation, upload — plus CPU and RAM samples taken while the job
ran. Nothing here changes how the pipeline works: the worker wraps
each real stage in a timer and records the seconds it actually
took. A stage that never runs for a job simply has no entry.

Storage: ``backend/data/job_timings.json`` (env override
``SHORTSAGE_JOB_TIMINGS_DATA_DIR`` — the None-aware form, same as
flags.py). One record per job id:
  {job_id, kind, project_id, user_email, video_name, status,
   video_minutes, started_at, finished_at,
   stages: [{stage, seconds, cpu_seconds, rss_mb, ...meta}],
   total_server_seconds, server_seconds_per_video_minute,
   cpu_seconds, avg_cpu_percent, peak_rss_mb,
   transcription_model, language}
``status`` comes from the live job record when the job finishes
(done / failed / cancelled) — failed jobs are recorded too, with
whatever stages completed before the failure.

CPU/RAM sampling: the worker threads share one process, so the
samples are process-wide and honest about it — ``cpu_seconds`` is
the process CPU time spent during the stage (from /proc on Linux,
``time.process_time`` elsewhere) and ``rss_mb`` is the process
resident set size at the stage end. Concurrent jobs share the
process, so per-job CPU is an attribution, not an isolation; the
admin page says so plainly.

Aggregates: the end-to-end number is grouped by PROJECT (one video
produces an upload job, an analyze job and a render job, so summing
video minutes across jobs would triple-count): total server seconds
across all of a project's jobs divided by that project's video
minutes, once. ``by_model`` groups the same way by the analyze
job's transcription model.

Cost: the admin sets a monthly server cost and AI cost (and the
currency they are in), plus the server size (cores) and the usable
share (default 50%). Monthly capacity = cores x 30 days x usable%
of server-seconds, divided by the average server seconds per video
minute. Cost per processing minute = (server cost + AI cost) /
capacity. Each plan's price per minute is its monthly price divided
by its monthly minutes (weekly_minutes x 52/12); the comparison is
green when the cost is under one third of the plan's price per
minute, red otherwise. No jobs yet means no average, no capacity
and no cost — the page says so instead of inventing numbers.
"""
import json
import os
import threading
import time
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_JOB_TIMINGS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "job_timings.json"

# Stage names — exactly the pipeline stages the benchmark tracks.
STAGES = (
    "download_upload",
    "ffprobe",
    "audio_extraction",
    "transcription",
    "ai_highlight_selection",
    "clip_render",
    "validation",
    "upload",
    # Smart reframe (Phase 4): the framing analysis is timed as its
    # own stage so its seconds stay visible separately from renders.
    "reframe_analysis",
)

DEFAULT_SETTINGS = {
    "monthly_server_cost": 0.0,
    "monthly_ai_cost": 0.0,
    "cost_currency": "INR",
    "server_cores": 0,  # 0 = auto (os.cpu_count())
    "usable_percent": 50,
}

MAX_RECORDS = 500  # newest jobs kept; the file never grows unbounded
SECONDS_PER_MONTH = 30 * 24 * 3600
WEEKS_PER_MONTH = 52 / 12

_LOCK = threading.RLock()


# --- CPU / RAM sampling (process-wide, /proc on Linux) -----------------------

def _clock_ticks() -> int:
    try:
        return int(os.sysconf("SC_CLK_TCK"))
    except (ValueError, OSError, AttributeError):
        return 100


def _proc_cpu_seconds() -> float:
    """Process CPU time (user + system) in seconds, or process_time
    as a fallback when /proc is unavailable."""
    try:
        with open("/proc/self/stat", encoding="utf-8") as f:
            parts = f.read().rsplit(") ", 1)[-1].split()
        # fields 14 (utime) and 15 (stime) after the comm field
        return (int(parts[11]) + int(parts[12])) / _clock_ticks()
    except Exception:  # noqa: BLE001 — non-Linux or unreadable /proc
        return time.process_time()


def _proc_rss_mb() -> float | None:
    """Process resident set size in MB, or None when unreadable."""
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(float(line.split()[1]) / 1024, 1)
    except Exception:  # noqa: BLE001
        return None
    return None


def _sample() -> dict:
    return {"cpu": _proc_cpu_seconds(), "rss_mb": _proc_rss_mb()}


# --- Store -------------------------------------------------------------------

def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {
                    "timings": data.get("timings") if isinstance(data.get("timings"), list) else [],
                    "settings": data.get("settings") if isinstance(data.get("settings"), dict) else {},
                }
        except (json.JSONDecodeError, OSError):
            pass
    return {"timings": [], "settings": {}}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _find(data: dict, job_id: str) -> dict | None:
    for rec in data["timings"]:
        if rec.get("job_id") == job_id:
            return rec
    return None


def _new_record(job_id: str, **meta) -> dict:
    return {
        "job_id": job_id,
        "kind": meta.get("kind"),
        "project_id": meta.get("project_id"),
        "user_email": meta.get("user_email"),
        "video_name": meta.get("video_name"),
        "status": "running",
        "video_minutes": None,
        "started_at": time.time(),
        "finished_at": None,
        "stages": [],
        "total_server_seconds": None,
        "server_seconds_per_video_minute": None,
        "cpu_seconds": None,
        "avg_cpu_percent": None,
        "peak_rss_mb": None,
        "transcription_model": None,
        "language": None,
    }


# --- Recording ---------------------------------------------------------------

def record_stage(job_id: str, stage: str, seconds: float, meta: dict | None = None,
                 kind: str | None = None, project_id: str | None = None,
                 user_email: str | None = None, video_name: str | None = None,
                 cpu_seconds: float | None = None, rss_mb: float | None = None) -> dict:
    """Append one measured stage to a job's record (creates the
    record on first use). ``seconds`` is the measured wall-clock
    duration. Thread-safe; never raises (timing must never break
    the pipeline)."""
    if stage not in STAGES:
        raise ValueError(f"Unknown timing stage: {stage}. Valid stages: {', '.join(STAGES)}.")
    with _LOCK:
        try:
            data = _load()
            rec = _find(data, job_id)
            if rec is None:
                rec = _new_record(job_id, kind=kind, project_id=project_id,
                                  user_email=user_email, video_name=video_name)
                data["timings"].append(rec)
            for key, value in (("kind", kind), ("project_id", project_id),
                               ("user_email", user_email), ("video_name", video_name)):
                if value is not None and not rec.get(key):
                    rec[key] = value
            entry = {"stage": stage, "seconds": round(max(0.0, float(seconds)), 3)}
            if cpu_seconds is not None:
                entry["cpu_seconds"] = round(max(0.0, float(cpu_seconds)), 3)
            if rss_mb is not None:
                entry["rss_mb"] = rss_mb
            for key, value in (meta or {}).items():
                if value is not None:
                    entry[key] = value
            rec["stages"].append(entry)
            _save(data)
            return dict(rec)
        except Exception:  # noqa: BLE001 — timing never breaks the pipeline
            return {}


class stage_timer:
    """Context manager: times one stage of a job and records it on
    exit, with CPU/RSS samples. ``set_meta()`` adds facts known only
    after the work ran (e.g. the render resolution). Usage::

        with job_timings.stage_timer(job_id, "transcription") as t:
            transcript = stt.transcribe(wav)
            t.set_meta(model=transcript["model"], language=transcript["language"])
    """

    def __init__(self, job_id: str, stage: str, **meta):
        self.job_id = job_id
        self.stage = stage
        self.meta = {k: v for k, v in meta.items() if v is not None}
        self._t0 = None
        self._sample0 = None

    def set_meta(self, **meta) -> None:
        for key, value in meta.items():
            if value is not None:
                self.meta[key] = value

    def __enter__(self):
        self._t0 = time.monotonic()
        self._sample0 = _sample()
        return self

    def __exit__(self, exc_type, exc, tb):
        seconds = time.monotonic() - (self._t0 or time.monotonic())
        sample1 = _sample()
        cpu = max(0.0, sample1["cpu"] - (self._sample0 or {}).get("cpu", sample1["cpu"]))
        try:
            record_stage(self.job_id, self.stage, seconds, meta=dict(self.meta),
                         cpu_seconds=cpu, rss_mb=sample1["rss_mb"])
        except Exception:  # noqa: BLE001
            pass
        return False


def set_job_meta(job_id: str, **fields) -> None:
    """Set facts on a job's record (transcription_model, language).
    Creates the record when missing. Never raises."""
    allowed = {"transcription_model", "language", "kind", "project_id", "user_email", "video_name"}
    with _LOCK:
        try:
            data = _load()
            rec = _find(data, job_id)
            if rec is None:
                rec = _new_record(job_id)
                data["timings"].append(rec)
            for key, value in fields.items():
                if key in allowed and value is not None:
                    rec[key] = value
            _save(data)
        except Exception:  # noqa: BLE001
            pass


def _job_status(job_id: str) -> str:
    """The job's live status from the progress store (done / failed /
    cancelled / queued), or 'running' when the job is unknown."""
    try:
        from . import progress as progress_mod

        job = progress_mod.JOBS.get(job_id)
        if job is None:
            return "unknown"
        return str(job.get("status") or "running")
    except Exception:  # noqa: BLE001
        return "unknown"


def _job_video_minutes(job_id: str) -> float | None:
    """Video minutes for a job, from the live job record's real
    duration (set by the upload validation probe)."""
    try:
        from . import progress as progress_mod

        job = progress_mod.JOBS.get(job_id)
        if job is None:
            return None
        duration = float(job.get("duration_sec") or 0)
        return round(duration / 60, 3) if duration > 0 else None
    except Exception:  # noqa: BLE001
        return None


def _job_meta(job_id: str) -> dict:
    """Kind / project / user / video name from the live job record.
    The upload job sets these when it records its first stage, but
    analyze and render jobs only ever record stages — without this
    their records stay anonymous (kind/project null) and the
    project grouping in aggregate() triple-counts the video minutes.
    Anything already set on the timing record wins; this only fills
    gaps."""
    try:
        from . import progress as progress_mod

        job = progress_mod.JOBS.get(job_id)
        if job is None:
            return {}
        return {
            "kind": job.get("kind"),
            "project_id": job.get("project_id"),
            "user_email": job.get("user_email"),
            "video_name": job.get("video_name"),
        }
    except Exception:  # noqa: BLE001
        return {}


def finish_job(job_id: str, status: str | None = None) -> dict | None:
    """Close out a job's timing record: sum the stages, read the
    job's status and video minutes, compute total_server_seconds,
    server_seconds_per_video_minute, CPU and peak RAM, and persist.
    Safe to call when the job has no stages (a record is still
    created so a failed job is never invisible). Never raises."""
    with _LOCK:
        try:
            data = _load()
            rec = _find(data, job_id)
            if rec is None:
                rec = _new_record(job_id)
                data["timings"].append(rec)
            stages = rec.get("stages") or []
            total = round(sum(float(s.get("seconds") or 0) for s in stages), 3)
            cpu = round(sum(float(s.get("cpu_seconds") or 0) for s in stages), 3)
            rss_values = [float(s["rss_mb"]) for s in stages if s.get("rss_mb") is not None]
            minutes = _job_video_minutes(job_id)
            if minutes is None:
                minutes = rec.get("video_minutes")
            for key, value in _job_meta(job_id).items():
                if value is not None and not rec.get(key):
                    rec[key] = value
            rec["status"] = status or _job_status(job_id)
            rec["finished_at"] = time.time()
            rec["video_minutes"] = minutes
            rec["total_server_seconds"] = total
            rec["server_seconds_per_video_minute"] = (
                round(total / minutes, 3) if minutes and minutes > 0 else None
            )
            rec["cpu_seconds"] = cpu
            rec["avg_cpu_percent"] = round(100 * cpu / total, 1) if total > 0 else None
            rec["peak_rss_mb"] = max(rss_values) if rss_values else None
            # Newest first, capped so the file never grows unbounded.
            data["timings"] = sorted(
                data["timings"], key=lambda r: r.get("started_at") or 0, reverse=True
            )[:MAX_RECORDS]
            _save(data)
            return dict(rec)
        except Exception:  # noqa: BLE001
            return None


# --- Reads -------------------------------------------------------------------

def get_timing(job_id: str) -> dict | None:
    """One job's timing record, or None."""
    with _LOCK:
        rec = _find(_load(), job_id)
        return dict(rec) if rec else None


def list_timings(limit: int = 50) -> list[dict]:
    """Timing records, newest first."""
    with _LOCK:
        data = _load()
        records = sorted(data["timings"], key=lambda r: r.get("started_at") or 0, reverse=True)
        return [dict(r) for r in records[: max(1, min(limit, MAX_RECORDS))]]


# --- Settings ----------------------------------------------------------------

def get_settings() -> dict:
    """Cost-test settings (stored values merged over the defaults).
    ``server_cores`` 0 means auto (os.cpu_count())."""
    with _LOCK:
        stored = _load().get("settings") or {}
    settings = dict(DEFAULT_SETTINGS)
    for key, value in stored.items():
        if key in settings:
            settings[key] = value
    return settings


def set_settings(patch: dict) -> dict:
    """Validate and store cost-test settings. Costs >= 0, cores 1-1024
    (0 = auto), usable percent 1-100, currency INR or USD. Raises
    ValueError on anything invalid. Returns the stored settings."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one setting to change.")
    unknown = sorted(set(patch) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ValueError(f"Unknown cost-test setting(s): {', '.join(unknown)}.")
    current = get_settings()
    merged = dict(current)
    for key, value in patch.items():
        if key in ("monthly_server_cost", "monthly_ai_cost"):
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number.") from None
            if number < 0:
                raise ValueError(f"{key} cannot be negative.")
            merged[key] = round(number, 2)
        elif key == "server_cores":
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError("server_cores must be a whole number.") from None
            if number < 0 or number > 1024:
                raise ValueError("server_cores must be between 0 (auto) and 1024.")
            merged[key] = number
        elif key == "usable_percent":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError("usable_percent must be a number.") from None
            if number <= 0 or number > 100:
                raise ValueError("usable_percent must be between 1 and 100.")
            merged[key] = number
        elif key == "cost_currency":
            currency = str(value or "").strip().upper()
            if currency not in ("INR", "USD"):
                raise ValueError("cost_currency must be INR or USD.")
            merged[key] = currency
    with _LOCK:
        data = _load()
        data["settings"] = merged
        _save(data)
    return dict(merged)


def effective_cores(settings: dict | None = None) -> int:
    """Server cores for the capacity maths: the stored value, or
    os.cpu_count() when it is 0/auto."""
    settings = settings or get_settings()
    cores = int(settings.get("server_cores") or 0)
    if cores > 0:
        return cores
    return int(os.cpu_count() or 2)


# --- Aggregates + cost -------------------------------------------------------

def aggregate() -> dict:
    """End-to-end averages, grouped by project (one video = one
    upload + one analyze + one render job; video minutes counted
    once per project). Returns the overall average server seconds
    per video minute, the same split by transcription model, job
    counts, and average CPU / peak RAM across finished jobs."""
    with _LOCK:
        records = [dict(r) for r in _load()["timings"]]
    # Group jobs by project; a job with no project id counts alone.
    projects: dict[str, dict] = {}
    for rec in records:
        key = rec.get("project_id") or f"job:{rec.get('job_id')}"
        bucket = projects.setdefault(key, {
            "video_minutes": None, "total_seconds": 0.0,
            "models": set(), "jobs": 0, "cpu_seconds": 0.0,
            "peak_rss_mb": None,
        })
        bucket["jobs"] += 1
        bucket["total_seconds"] += float(rec.get("total_server_seconds") or 0)
        bucket["cpu_seconds"] += float(rec.get("cpu_seconds") or 0)
        if rec.get("video_minutes"):
            bucket["video_minutes"] = float(rec["video_minutes"])
        if rec.get("transcription_model"):
            bucket["models"].add(str(rec["transcription_model"]))
        if rec.get("peak_rss_mb") is not None:
            bucket["peak_rss_mb"] = max(bucket["peak_rss_mb"] or 0, float(rec["peak_rss_mb"]))
    measured = [b for b in projects.values()
                if b["video_minutes"] and b["video_minutes"] > 0 and b["total_seconds"] > 0]
    total_seconds = sum(b["total_seconds"] for b in measured)
    total_minutes = sum(b["video_minutes"] for b in measured)
    overall = round(total_seconds / total_minutes, 3) if total_minutes > 0 else None
    # By transcription model: same grouping, split by model.
    by_model: dict[str, dict] = {}
    for bucket in measured:
        for model in bucket["models"] or {"(no transcription)"}:
            entry = by_model.setdefault(model, {"jobs": 0, "video_minutes": 0.0, "total_seconds": 0.0})
            entry["jobs"] += bucket["jobs"]
            entry["video_minutes"] = round(entry["video_minutes"] + bucket["video_minutes"], 3)
            entry["total_seconds"] = round(entry["total_seconds"] + bucket["total_seconds"], 3)
    by_model_list = [
        {"model": model,
         "jobs": entry["jobs"],
         "video_minutes": entry["video_minutes"],
         "avg_server_seconds_per_video_minute": round(
             entry["total_seconds"] / entry["video_minutes"], 3) if entry["video_minutes"] > 0 else None}
        for model, entry in sorted(by_model.items())
    ]
    cpu_total = sum(b["cpu_seconds"] for b in measured)
    avg_cpu = round(100 * cpu_total / total_seconds, 1) if total_seconds > 0 else None
    rss_values = [b["peak_rss_mb"] for b in measured if b.get("peak_rss_mb")]
    return {
        "jobs_measured": sum(b["jobs"] for b in measured),
        "projects_measured": len(measured),
        "video_minutes_measured": round(total_minutes, 3),
        "avg_server_seconds_per_video_minute": overall,
        "by_model": by_model_list,
        "avg_cpu_percent": avg_cpu,
        "avg_peak_rss_mb": round(sum(rss_values) / len(rss_values), 1) if rss_values else None,
    }


def plan_price_per_minute(plan, currency: str) -> float | None:
    """A plan's price per processing minute in a currency: the
    monthly price divided by the plan's monthly minutes
    (weekly_minutes x 52/12). None for Free (price 0), contact
    plans (no price) and custom/unlimited plans (no weekly limit)."""
    weekly = getattr(plan, "weekly_minutes", None)
    if not weekly or weekly <= 0:
        return None
    if currency == "INR":
        monthly_minor = getattr(plan, "price_monthly_inr_paise", None)
    else:
        monthly_minor = getattr(plan, "price_monthly_usd_cents", None)
    if monthly_minor is None:
        return None
    monthly_minutes = float(weekly) * WEEKS_PER_MONTH
    if monthly_minutes <= 0:
        return None
    return round((float(monthly_minor) / 100) / monthly_minutes, 4)


def cost_summary() -> dict:
    """Everything the Cost test page needs: the aggregates, the
    capacity maths from the admin's server inputs, the resulting
    cost per processing minute, and the comparison against each
    plan's price per minute (green = cost under one third of the
    plan's price per minute, red = at or over it)."""
    from . import plans as plans_mod

    settings = get_settings()
    cores = effective_cores(settings)
    usable = float(settings.get("usable_percent") or 50)
    agg = aggregate()
    avg = agg.get("avg_server_seconds_per_video_minute")
    monthly_server_seconds = cores * SECONDS_PER_MONTH * (usable / 100)
    capacity = None
    if avg and avg > 0:
        capacity = round(monthly_server_seconds / avg, 1)
    monthly_total_cost = round(float(settings.get("monthly_server_cost") or 0)
                               + float(settings.get("monthly_ai_cost") or 0), 2)
    cost_per_minute = None
    if capacity and capacity > 0 and monthly_total_cost > 0:
        cost_per_minute = round(monthly_total_cost / capacity, 4)
    elif capacity and capacity > 0:
        cost_per_minute = 0.0
    currency = str(settings.get("cost_currency") or "INR").upper()
    plans_out = []
    for plan in plans_mod.load_all_plans():
        if getattr(plan, "pricing_mode", "fixed") != "fixed":
            continue
        price = plan_price_per_minute(plan, currency)
        if price is None or price == 0:
            # Free (price 0), contact and custom plans have no price
            # per minute to compare against — never red.
            status = "free" if price == 0 else "no_price"
            plans_out.append({
                "slug": plan.slug, "name": plan.name,
                "price_per_minute": price, "threshold": None, "status": status,
            })
            continue
        threshold = round(price / 3, 4)
        if cost_per_minute is None:
            status = "unknown"
        elif cost_per_minute < threshold:
            status = "green"
        else:
            status = "red"
        plans_out.append({
            "slug": plan.slug, "name": plan.name,
            "price_per_minute": price, "threshold": threshold, "status": status,
        })
    return {
        **agg,
        "settings": settings,
        "server_cores": cores,
        "monthly_server_seconds": round(monthly_server_seconds, 1),
        "monthly_capacity_video_minutes": capacity,
        "monthly_total_cost": monthly_total_cost,
        "cost_per_processing_minute": cost_per_minute,
        "cost_currency": currency,
        "plans": plans_out,
        "recent_jobs": list_timings(limit=25),
    }
