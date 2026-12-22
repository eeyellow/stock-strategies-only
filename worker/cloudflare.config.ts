import { bindings, defineConfig, triggers } from "cf/config";

export default defineConfig({
	worker: {
		name: "stock-cron-trigger",
		compatibilityDate: "2026-12-17",
		entrypoint: "./stock-cron-trigger.js",
		workersDev: true,
		previewUrls: false,
		logpush: false,
		observability: {
			enabled: true,
			headSamplingRate: 1,
			redactQueryString: false,
			issues: {
				enabled: true,
			},
			logs: {
				enabled: true,
				headSamplingRate: 1,
				invocationLogs: true,
				persist: true,
			},
			traces: {
				enabled: true,
				headSamplingRate: 1,
				persist: true,
			},
		},
		env: {
			GITHUB_TOKEN: bindings.secret(),
			REPORT_UPLOAD_TOKEN: bindings.secret(),
			REPORTS_KV: bindings.kv({ id: "ec0620ae907f4bc39d320a17b378ed70" }),
		},
		triggers: [
			triggers.scheduled({
				schedule: "0 0 * * MON-FRI",
			}),
			triggers.scheduled({
				schedule: "30 6 * * MON-FRI",
			}),
		],
	},
});
