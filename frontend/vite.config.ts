import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

const PROXY_PATHS = [
  "/api",
  "/data",
  "/auth",
  "/sessions",
  "/settings/llm",
  "/settings/data-sources",
  "/settings/custom-providers",
  "/channels",
  "/mandate",
  "/live",
  "/upload",
  "/shadow-reports",
  "/scheduled-runs",
  "/options",
];

export default defineConfig(({ mode }) => {
  // The published Vela ESM already combines the renderer into one unsplittable module.
  // Use the matching tagged sources for both entries so they share one renderer registry.
  const vela = path.resolve(import.meta.dirname, "node_modules/vela-source/src");
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.VITE_API_URL || "http://127.0.0.1:8899";
  const apiProxy = { target: apiTarget, changeOrigin: true };
  const apiProxyWithHtmlFallback = {
    ...apiProxy,
    bypass(req: { headers: { accept?: string } }) {
      if (req.headers.accept?.includes("text/html")) {
        return "/index.html";
      }
    },
  };

  return {
    plugins: [react()],
    resolve: {
      alias: {
        "@": path.resolve(import.meta.dirname, "./src"),
        "@luxalgo/vela/plugin": path.join(vela, "plugin.ts"),
        "@luxalgo/vela": path.join(vela, "index.ts"),
      },
    },
    server: {
      port: 5899,
      proxy: {
        ...Object.fromEntries(PROXY_PATHS.map((p) => [p, apiProxy])),
        // SPA RunDetail page — only the two-segment ``/runs/{id}``
        // form should fall back to ``index.html`` on browser navigation.
        // ``/runs/{id}/code`` and ``/runs/{id}/pine`` are API-only and
        // must keep proxying to the backend even when Accept is text/html.
        "^/runs/[^/]+/?$": apiProxyWithHtmlFallback,
        "/runs": apiProxy,
        "/correlation": apiProxyWithHtmlFallback,
        // /options is both the SPA Options Lab route and an API prefix
        // (/options/payoff, /options/chain) — same dual role as /correlation.
        // Overrides the plain PROXY_PATHS entry above.
        "/options": apiProxyWithHtmlFallback,
        "^/alpha(?:/|$)": apiProxy,
      },
    },
    build: {
      rollupOptions: {
        output: {
          codeSplitting: {
            groups: [
              { name: "vendor-react", test: /node_modules\/(react|react-dom|react-router)\// },
              { name: "vendor-series", test: /node_modules\/echarts\/lib\/chart\// },
              { name: "vendor-renderer", priority: 1, test: /node_modules\/zrender\// },
              // Rolldown groups modules before minification. Keep small dependencies together.
              { name: "vela", test: /node_modules\/vela-source\//, maxSize: 850_000, minSize: 60_000 },
            ],
          },
        },
      },
    },
  };
});
