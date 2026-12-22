const REPO = "eeyellow/stock-strategies-only";
const BRANCH = "main";
const MAX_REPORT_BYTES = 1024 * 1024; // 1 MB
const REPORT_TTL_SECONDS = 60 * 60 * 24 * 90; // 90 天

// 只比對前兩欄「分 時」，不管星期寫 MON-FRI / mon-fri / 2-6 都一定對得上
const TIME_TO_WORKFLOW = {
  "0 0": "premarket.yml", // UTC 00:00 = 台灣時間 08:00 夜盤盤前快報
  "30 6": "daily.yml", // UTC 06:30 = 台灣時間 14:30 每日選股報告
};

const REPORT_DATE_PATH_RE = /^\/(r|p)\/(\d{4}-\d{2}-\d{2})$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const REPORT_TYPES = {
  daily: { keyPrefix: "report", pathPrefix: "r" },
  premarket: { keyPrefix: "premarket", pathPrefix: "p" },
};

const HTML_SECURITY_HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Cache-Control": "private, max-age=300",
  "X-Robots-Tag": "noindex, nofollow",
  "X-Content-Type-Options": "nosniff",
  "Content-Security-Policy":
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
};

async function triggerWorkflow(workflowFile, token) {
  if (!token) {
    throw new Error("Missing GITHUB_TOKEN secret in Worker environment");
  }

  const url = `https://api.github.com/repos/${REPO}/actions/workflows/${workflowFile}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "cloudflare-worker-cron",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: BRANCH }),
  });

  if (!res.ok) {
    const bodyText = (await res.text()).slice(0, 500);
    throw new Error(`GitHub API ${res.status}: ${bodyText}`);
  }

  return res.status;
}

async function constantTimeEqual(a, b) {
  const encoder = new TextEncoder();
  const [hashA, hashB] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(a)),
    crypto.subtle.digest("SHA-256", encoder.encode(b)),
  ]);
  const viewA = new Uint8Array(hashA);
  const viewB = new Uint8Array(hashB);
  let diff = 0;
  for (let i = 0; i < viewA.length; i++) {
    diff |= viewA[i] ^ viewB[i];
  }
  return diff === 0;
}

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

async function readBoundedText(request, maxBytes) {
  const contentLength = request.headers.get("Content-Length");
  if (contentLength && Number(contentLength) > maxBytes) {
    return { tooLarge: true, text: "" };
  }
  if (!request.body) {
    return { tooLarge: false, text: "" };
  }
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      return { tooLarge: true, text: "" };
    }
    chunks.push(value);
  }
  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { tooLarge: false, text: new TextDecoder().decode(merged) };
}

async function handleReportUpload(request, env, origin) {
  if (!env.REPORT_UPLOAD_TOKEN || !env.REPORTS_KV) {
    console.error(JSON.stringify({ event: "report_upload_misconfigured" }));
    return jsonResponse({ ok: false, error: "Server not configured" }, 500);
  }

  const authHeader = request.headers.get("Authorization") || "";
  const match = /^Bearer\s+(.+)$/.exec(authHeader);
  if (!match || !(await constantTimeEqual(match[1], env.REPORT_UPLOAD_TOKEN))) {
    console.warn(JSON.stringify({ event: "report_upload_rejected" }));
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }

  const { tooLarge, text } = await readBoundedText(request, MAX_REPORT_BYTES);
  if (tooLarge) {
    return jsonResponse({ ok: false, error: "Payload too large" }, 413);
  }

  let payload;
  try {
    payload = JSON.parse(text);
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON" }, 400);
  }

  const date = typeof payload?.date === "string" ? payload.date.trim() : "";
  const html = typeof payload?.html === "string" ? payload.html : "";
  const type = typeof payload?.type === "string" ? payload.type.trim() : "daily";
  const typeCfg = Object.hasOwn(REPORT_TYPES, type) ? REPORT_TYPES[type] : null;
  if (!typeCfg || !DATE_RE.test(date) || !html.trim()) {
    return jsonResponse({ ok: false, error: "Invalid type, date, or html" }, 400);
  }

  await env.REPORTS_KV.put(`${typeCfg.keyPrefix}:${date}`, html, {
    expirationTtl: REPORT_TTL_SECONDS,
    metadata: { type, date, updatedAt: new Date().toISOString() },
  });

  const url = `${origin}/${typeCfg.pathPrefix}/${date}`;
  console.log(
    JSON.stringify({
      event: "report_uploaded",
      type,
      date,
      bytes: new TextEncoder().encode(html).byteLength,
    })
  );
  return jsonResponse({ ok: true, id: date, type, url }, 201);
}

async function handleReportView(pathPrefix, date, env) {
  if (!env.REPORTS_KV) {
    return new Response("Service Unavailable", { status: 503 });
  }
  const type = pathPrefix === "p" ? "premarket" : "daily";
  const keyPrefix = REPORT_TYPES[type].keyPrefix;
  const html = await env.REPORTS_KV.get(`${keyPrefix}:${date}`);
  if (html === null) {
    console.log(JSON.stringify({ event: "report_not_found", type, date }));
    return new Response(
      '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>找不到報告</title></head><body style="font-family:sans-serif;padding:40px 20px;text-align:center"><h2>找不到報告或已過期</h2><p>報告保留 90 天，請確認連結是否正確。</p></body></html>',
      { status: 404, headers: HTML_SECURITY_HEADERS }
    );
  }
  console.log(JSON.stringify({ event: "report_viewed", type, date }));
  return new Response(html, { status: 200, headers: HTML_SECURITY_HEADERS });
}

export default {
  async scheduled(controller, env, ctx) {
    const cron = (controller.cron || "").trim();
    const timeKey = cron.split(/\s+/).slice(0, 2).join(" ");
    const workflow = TIME_TO_WORKFLOW[timeKey];
    const scheduledTime = new Date(controller.scheduledTime).toISOString();

    console.log(
      JSON.stringify({
        event: "cron_fired",
        cron,
        timeKey,
        workflow: workflow || null,
        scheduledTime,
      })
    );

    if (!workflow) {
      const error = `Unknown cron expression: "${cron}"`;
      console.error(
        JSON.stringify({
          event: "cron_error",
          cron,
          timeKey,
          scheduledTime,
          error,
        })
      );
      throw new Error(error);
    }

    try {
      const status = await triggerWorkflow(workflow, env.GITHUB_TOKEN);
      console.log(
        JSON.stringify({
          event: "cron_dispatched",
          cron,
          workflow,
          repo: REPO,
          branch: BRANCH,
          scheduledTime,
          githubStatus: status,
        })
      );
    } catch (err) {
      console.error(
        JSON.stringify({
          event: "cron_failed",
          cron,
          workflow,
          repo: REPO,
          branch: BRANCH,
          scheduledTime,
          error: err instanceof Error ? err.message : String(err),
        })
      );
      throw err;
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse({ ok: true });
    }

    if (request.method === "PUT" && url.pathname === "/api/reports") {
      return handleReportUpload(request, env, url.origin);
    }

    if (request.method === "GET") {
      const dateMatch = REPORT_DATE_PATH_RE.exec(url.pathname);
      if (dateMatch) {
        return handleReportView(dateMatch[1], dateMatch[2], env);
      }
    }

    return new Response("Not Found", { status: 404 });
  },
};
