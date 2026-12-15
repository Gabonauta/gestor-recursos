import webpush from "npm:web-push@3.6.7";
import { timingSafeEqual } from "node:crypto";

type Job = {
  job_id: string;
  notice_id: string;
  notice_kind?: string;
  endpoint: string;
  p256dh: string;
  auth: string;
  attempt: number;
};
const hosts = new Set(["fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"]);
const enc = new TextEncoder();

function matchesSecret(expected: string, received: string) {
  const a = enc.encode(expected), b = enc.encode(received);
  return a.length === b.length && timingSafeEqual(a, b);
}

function safeEndpoint(raw: string) {
  const url = new URL(raw);
  return url.protocol === "https:" && hosts.has(url.hostname) && !url.port
    && !url.username && !url.password && !url.hash && url.pathname !== "/";
}

async function rpc(name: string, body: Record<string, unknown>) {
  const project = Deno.env.get("SUPABASE_URL");
  const key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!project || !key) throw Error("Dispatcher not configured");
  const result = await fetch(`${project}/rest/v1/rpc/${name}`, {
    method: "POST",
    headers: { apikey: key, authorization: `Bearer ${key}`, "content-type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
  });
  if (!result.ok) throw Error(`Queue RPC HTTP ${result.status}`);
  return result.status === 204 ? null : await result.json();
}

async function sendPushJob(job: Job, vapid: { subject: string; publicKey: string; privateKey: string }) {
  let outcome = "failed";
  try {
    if (safeEndpoint(job.endpoint) && /^\d{1,19}$/.test(job.notice_id)) {
      // Authorize only known push hosts above; never follow HTTP redirects.
      const req = webpush.generateRequestDetails(
        { endpoint: job.endpoint, keys: { p256dh: job.p256dh, auth: job.auth } },
        JSON.stringify({ id: job.notice_id, kind: job.notice_kind === "card_cutoff" ? "card_cutoff" : "movement" }),
        { vapidDetails: vapid, TTL: 900, urgency: "normal", topic: "goal-" + job.notice_id },
      );
      try {
        const headers = new Headers(req.headers);
        headers.delete("Content-Length");
        const response = await fetch(req.endpoint, {
          method: "POST", headers, body: new Uint8Array(req.body ?? []),
          redirect: "error", signal: AbortSignal.timeout(6000),
        });
        await response.body?.cancel().catch(() => {});
        if (response.ok) outcome = "sent";
        else if ([404, 410].includes(response.status)) outcome = "expired";
        else if (response.status === 429 || response.status >= 500) outcome = "retry";
        else if ([401, 403].includes(response.status)) {
          // A server key problem is not a reason to unsubscribe someone's device.
          outcome = "retry";
        }
      } catch {
        outcome = "retry";
      }
    }
  } catch {
    // Malformed subscription. Never log endpoints, user data, or keys.
  }
  await rpc("goal_finish_push", { job: job.job_id, leased_attempt: job.attempt, outcome });
  return outcome;
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return new Response(null, { status: 405 });
  const dispatchToken = req.headers.get("x-goal-dispatch") ?? "";
  const secret = Deno.env.get("GOAL_PUSH_DISPATCH_SECRET") ?? "";
  try {
    let settings: { subject: string; publicKey: string; privateKey: string } | null;
    if (secret) {
      if (secret.length < 32 || !matchesSecret(secret, dispatchToken)) return new Response(null, { status: 401 });
      settings = {
        subject: Deno.env.get("GOAL_PUSH_VAPID_SUBJECT") ?? "",
        publicKey: Deno.env.get("GOAL_PUSH_VAPID_PUBLIC") ?? "",
        privateKey: Deno.env.get("GOAL_PUSH_VAPID_PRIVATE") ?? "",
      };
    } else {
      if (!/^[a-f0-9]{64}$/.test(dispatchToken)) return new Response(null, { status: 401 });
      settings = await rpc("goal_push_runtime_config", { dispatch: dispatchToken });
      if (!settings) return new Response(null, { status: 401 });
    }
    const { subject, publicKey, privateKey } = settings;
    // Fail before claiming jobs if a release forgot to configure the sender.
    webpush.setVapidDetails(subject, publicKey, privateKey);
    const jobs = await rpc("goal_claim_push", {}) as Job[];
    const counts: Record<string, number> = {};
    for (let i = 0; i < jobs.length; i += 10) {
      const batch = await Promise.allSettled(jobs.slice(i, i + 10).map(
        (job) => sendPushJob(job, { subject, publicKey, privateKey }),
      ));
      for (const result of batch) {
        const key = result.status === "fulfilled" ? result.value : "queue_error";
        counts[key] = (counts[key] ?? 0) + 1;
      }
    }
    return Response.json(counts);
  } catch (err) {
    console.error("Goal Push failed to process queue", err instanceof Error && /^Queue RPC HTTP/.test(err.message) ? err.message : "");
    return new Response(null, { status: 503 });
  }
});
