// The live demo on Cloudflare: an assets-only Worker serving the static WebAssembly build.
// Deploy: `bash scripts/build-site.sh`, then `cf deploy site` (Cloudflare's cf CLI).
// No server code runs: the app and the matching engine run in the visitor's browser.
export default {
	worker: {
		name: "payment-reconciliation",
		compatibilityDate: "2026-07-11",
		// A Custom Domain on the mprathi.com zone; Cloudflare adds the DNS record.
		domains: ["recon.mprathi.com"],
	},
};
