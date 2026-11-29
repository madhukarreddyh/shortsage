// ShortSage Public API — full integration example (Node, no dependencies).
//
// Run against the real API:
//   SHORTSAGE_API_KEY=sk_live_... SHORTSAGE_API_BASE_URL=http://127.0.0.1:8104 \
//     node docs/public-api/examples/node.mjs [path/to/video.mp4]
//
// Flow: health -> upload -> wait for validation -> analyze -> wait ->
// list clips -> render -> wait -> list clips -> download -> wallet ->
// analytics. Every step checks its HTTP status and fails loudly.
// Reuse mode: SHORTSAGE_API_VIDEO_ID skips upload + analyze.
import { readFileSync, writeFileSync } from "node:fs";

const BASE = process.env.SHORTSAGE_API_BASE_URL ?? "http://127.0.0.1:8104";
const KEY = process.env.SHORTSAGE_API_KEY ?? "";
if (!KEY) {
  console.error("SHORTSAGE_API_KEY is required (create one from your API access page).");
  process.exit(1);
}

async function call(method, path, body, extraHeaders = {}) {
  const headers = { "X-API-Key": KEY, ...extraHeaders };
  let payload;
  if (body !== undefined) {
    payload = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(BASE + path, { method, headers, body: payload });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path} -> HTTP ${res.status}: ${text.slice(0, 300)}`);
  return text ? JSON.parse(text) : {};
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitJob(videoId, jobId, what, timeoutSec = 600) {
  const deadline = Date.now() + timeoutSec * 1000;
  while (Date.now() < deadline) {
    const { job } = await call("GET", `/v1/videos/${videoId}/jobs/${jobId}`);
    console.log(`  ${what}: status=${job.status} percent=${job.percent} stage=${job.stage}`);
    if (job.status === "done") return job;
    if (job.status === "failed" || job.status === "cancelled") {
      throw new Error(`${what} failed: ${JSON.stringify(job)}`);
    }
    await sleep(2000);
  }
  throw new Error(`${what} timed out after ${timeoutSec}s`);
}

const videoPath = process.argv[2] ?? "backend/tests/media/test_en.mp4";
let videoId = process.env.SHORTSAGE_API_VIDEO_ID ?? "";

console.log("== 1. health ==");
console.log(await call("GET", "/v1/health"));

if (!videoId) {
  console.log(`== 2. upload ${videoPath} ==`);
  const form = new FormData();
  form.append("name", "node example");
  form.append("file", new File([readFileSync(videoPath)], "test_en.mp4", { type: "video/mp4" }));
  const res = await fetch(BASE + "/v1/videos", {
    method: "POST",
    headers: { "X-API-Key": KEY },
    body: form,
  });
  if (!res.ok) throw new Error(`POST /v1/videos -> HTTP ${res.status}: ${(await res.text()).slice(0, 300)}`);
  const up = await res.json();
  console.log(up);
  videoId = up.video_id;

  console.log("== 3. wait for upload validation ==");
  for (let i = 0; i < 60; i++) {
    const v = await call("GET", `/v1/videos/${videoId}`);
    console.log(`  status=${v.status}`);
    if (v.status === "ready") break;
    if (v.status === "failed") throw new Error("upload validation failed");
    await sleep(2000);
  }

  console.log("== 4. analyze ==");
  const an = await call("POST", `/v1/videos/${videoId}/analyze`, { language: "en" },
    { "Idempotency-Key": "node-example-analyze-1" });
  console.log(an);
  console.log("== 5. wait for analysis ==");
  await waitJob(videoId, an.job.id, "analyze");
} else {
  console.log(`== reuse video ${videoId} (skipping upload + analyze) ==`);
}

console.log("== 6. list clips (before render) ==");
console.log(await call("GET", `/v1/videos/${videoId}/clips`));

console.log("== 7. render ==");
const rn = await call("POST", `/v1/videos/${videoId}/render`, {},
  { "Idempotency-Key": "node-example-render-1" });
console.log(rn);
console.log("== 8. wait for render ==");
await waitJob(videoId, rn.job.id, "render");

console.log("== 9. list clips (after render) ==");
const { clips } = await call("GET", `/v1/videos/${videoId}/clips`);
console.log(clips);
if (!clips.length) throw new Error("no clips rendered");
const clipId = clips[0].clip_id;

console.log(`== 10. download clip ${clipId} ==`);
const dl = await fetch(BASE + `/v1/clips/${clipId}/download`, { headers: { "X-API-Key": KEY } });
if (!dl.ok) throw new Error(`download -> HTTP ${dl.status}`);
const buf = Buffer.from(await dl.arrayBuffer());
const out = `/tmp/shortsage-api-example-${clipId}.mp4`;
writeFileSync(out, buf);
console.log(`saved ${out} (${buf.length} bytes)`);

console.log("== 11. wallet ==");
console.log(await call("GET", "/v1/wallet"));
console.log("== 12. analytics ==");
console.log(await call("GET", "/v1/analytics"));

console.log(`OK: video_id=${videoId} clip_id=${clipId}`);
