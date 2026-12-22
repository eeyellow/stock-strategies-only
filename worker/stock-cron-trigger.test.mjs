import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import worker from "./stock-cron-trigger.js";

function createMockEnv(overrides = {}) {
	const store = new Map();
	return {
		store,
		env: {
			GITHUB_TOKEN: "gh-test-token",
			REPORT_UPLOAD_TOKEN: "upload-test-secret",
			REPORTS_KV: {
				async put(key, value, options) {
					store.set(key, { value, options });
				},
				async get(key) {
					return store.has(key) ? store.get(key).value : null;
				},
			},
			...overrides,
		},
	};
}

const originalFetch = globalThis.fetch;
afterEach(() => {
	globalThis.fetch = originalFetch;
});

describe("stock-cron-trigger fetch routes", () => {
	it("returns 200 ok on GET /health", async () => {
		const { env } = createMockEnv();
		const res = await worker.fetch(
			new Request("https://stock-cron-trigger.eeyellow.workers.dev/health"),
			env
		);
		assert.equal(res.status, 200);
		assert.deepEqual(await res.json(), { ok: true });
	});

	it("rejects unauthorized uploads with 401", async () => {
		const { env } = createMockEnv();
		const reqNoAuth = new Request("https://example.workers.dev/api/reports", {
			method: "PUT",
			body: JSON.stringify({ date: "2026-12-23", html: "<h1>x</h1>" }),
		});
		assert.equal((await worker.fetch(reqNoAuth, env)).status, 401);

		const reqBadAuth = new Request("https://example.workers.dev/api/reports", {
			method: "PUT",
			headers: { Authorization: "Bearer wrong", "Content-Type": "application/json" },
			body: JSON.stringify({ date: "2026-12-23", html: "<h1>x</h1>" }),
		});
		assert.equal((await worker.fetch(reqBadAuth, env)).status, 401);
	});

	it("returns 500 when Worker upload bindings are missing", async () => {
		const { env } = createMockEnv({ REPORT_UPLOAD_TOKEN: "" });
		const req = new Request("https://example.workers.dev/api/reports", {
			method: "PUT",
			headers: { Authorization: "Bearer anything" },
			body: JSON.stringify({ date: "2026-12-23", html: "<h1>x</h1>" }),
		});
		assert.equal((await worker.fetch(req, env)).status, 500);
	});

	it("rejects invalid JSON, date, html, and type with 400", async () => {
		const { env } = createMockEnv();
		const headers = {
			Authorization: "Bearer upload-test-secret",
			"Content-Type": "application/json",
		};
		const badBodies = [
			"{not-json",
			JSON.stringify({ date: "2026/12/23", html: "<h1>x</h1>" }),
			JSON.stringify({ date: "2026-12-23", html: "   " }),
			JSON.stringify({ type: "unknown", date: "2026-12-23", html: "<h1>x</h1>" }),
		];
		for (const body of badBodies) {
			const res = await worker.fetch(
				new Request("https://example.workers.dev/api/reports", {
					method: "PUT",
					headers,
					body,
				}),
				env
			);
			assert.equal(res.status, 400, `Expected 400 for body=${body}`);
		}
	});

	it("rejects payloads exceeding 1 MB with 413 (streamed and Content-Length)", async () => {
		const { env } = createMockEnv();
		const headers = {
			Authorization: "Bearer upload-test-secret",
			"Content-Type": "application/json",
		};
		const bigBody = JSON.stringify({ date: "2026-12-23", html: "a".repeat(1024 * 1024 + 16) });
		const resStreamed = await worker.fetch(
			new Request("https://example.workers.dev/api/reports", {
				method: "PUT",
				headers,
				body: bigBody,
			}),
			env
		);
		assert.equal(resStreamed.status, 413);

		const resHeader = await worker.fetch(
			new Request("https://example.workers.dev/api/reports", {
				method: "PUT",
				headers: { ...headers, "Content-Length": String(2 * 1024 * 1024) },
				body: JSON.stringify({ date: "2026-12-23", html: "small" }),
			}),
			env
		);
		assert.equal(resHeader.status, 413);
	});

	it("stores daily (/r/) and premarket (/p/) separately with TTL and serves security headers", async () => {
		const { env, store } = createMockEnv();
		const headers = {
			Authorization: "Bearer upload-test-secret",
			"Content-Type": "application/json",
		};

		const r1 = await worker.fetch(
			new Request("https://example.workers.dev/api/reports", {
				method: "PUT",
				headers,
				body: JSON.stringify({ date: "2026-12-23", html: "<h1>daily v1</h1>" }),
			}),
			env
		);
		assert.equal(r1.status, 201);
		assert.equal((await r1.json()).url, "https://example.workers.dev/r/2026-12-23");

		// 同日覆蓋為 v2
		await worker.fetch(
			new Request("https://example.workers.dev/api/reports", {
				method: "PUT",
				headers,
				body: JSON.stringify({ date: "2026-12-23", html: "<h1>daily v2</h1>" }),
			}),
			env
		);
		assert.equal(store.get("report:2026-12-23").options.expirationTtl, 60 * 60 * 24 * 90);

		const p1 = await worker.fetch(
			new Request("https://example.workers.dev/api/reports", {
				method: "PUT",
				headers,
				body: JSON.stringify({ type: "premarket", date: "2026-12-23", html: "<h1>pm</h1>" }),
			}),
			env
		);
		assert.equal(p1.status, 201);
		assert.equal((await p1.json()).url, "https://example.workers.dev/p/2026-12-23");

		const viewDaily = await worker.fetch(new Request("https://example.workers.dev/r/2026-12-23"), env);
		assert.equal(viewDaily.status, 200);
		assert.equal(await viewDaily.text(), "<h1>daily v2</h1>");
		assert.match(viewDaily.headers.get("Content-Security-Policy"), /default-src 'none'/);
		assert.equal(viewDaily.headers.get("X-Robots-Tag"), "noindex, nofollow");
		assert.equal(viewDaily.headers.get("X-Content-Type-Options"), "nosniff");

		const viewPm = await worker.fetch(new Request("https://example.workers.dev/p/2026-12-23"), env);
		assert.equal(viewPm.status, 200);
		assert.equal(await viewPm.text(), "<h1>pm</h1>");
	});

	it("returns 404 for missing dates, legacy random slugs, and unknown paths", async () => {
		const { env } = createMockEnv();
		assert.equal((await worker.fetch(new Request("https://example.workers.dev/r/2026-01-01"), env)).status, 404);
		assert.equal((await worker.fetch(new Request("https://example.workers.dev/p/2026-01-01"), env)).status, 404);
		assert.equal((await worker.fetch(new Request("https://example.workers.dev/r/2026-12-23-0123456789abcdef"), env)).status, 404);
		assert.equal((await worker.fetch(new Request("https://example.workers.dev/unknown"), env)).status, 404);
	});
});

describe("stock-cron-trigger scheduled handler", () => {
	it("dispatches premarket.yml and daily.yml matching cron time key", async () => {
		const { env } = createMockEnv();
		const calledUrls = [];
		globalThis.fetch = async (url, init) => {
			calledUrls.push({ url: String(url), method: init.method, auth: init.headers.Authorization });
			return new Response(null, { status: 204 });
		};

		await worker.scheduled({ cron: "0 0 * * MON-FRI", scheduledTime: Date.UTC(2026, 11, 23, 0, 0) }, env, {});
		await worker.scheduled({ cron: "30 6 * * mon-fri", scheduledTime: Date.UTC(2026, 11, 23, 6, 30) }, env, {});

		assert.equal(calledUrls.length, 2);
		assert.match(calledUrls[0].url, /\/workflows\/premarket\.yml\/dispatches$/);
		assert.match(calledUrls[1].url, /\/workflows\/daily\.yml\/dispatches$/);
		assert.equal(calledUrls[0].auth, "Bearer gh-test-token");
	});

	it("throws on unknown cron expression, missing token, or GitHub API error", async () => {
		const { env } = createMockEnv();
		await assert.rejects(
			() => worker.scheduled({ cron: "15 3 * * MON-FRI", scheduledTime: Date.now() }, env, {}),
			/Unknown cron/
		);

		const { env: noTokEnv } = createMockEnv({ GITHUB_TOKEN: "" });
		await assert.rejects(
			() => worker.scheduled({ cron: "0 0 * * MON-FRI", scheduledTime: Date.now() }, noTokEnv, {}),
			/Missing GITHUB_TOKEN/
		);

		globalThis.fetch = async () => new Response("bad credentials", { status: 401 });
		await assert.rejects(
			() => worker.scheduled({ cron: "30 6 * * MON-FRI", scheduledTime: Date.now() }, env, {}),
			/GitHub API 401/
		);
	});
});
