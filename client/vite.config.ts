import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "path";
import { readFile } from "node:fs/promises";
import { bifrostModuleStubs } from "./src/build-plugins/bifrost-module-stubs.ts";

function embeddedFramePolicy(): Plugin {
	return {
		name: "embedded-frame-policy",
		configureServer(server) {
			server.middlewares.use(async (request, response, next) => {
				const pathname = new URL(request.url || "/", "http://localhost")
					.pathname;
				const publicMatch = pathname.match(
					/^\/embedded\/forms\/public\/([^/]+)$/,
				);
				const hmacMatch = pathname.match(
					/^\/embedded\/forms\/hmac\/([0-9a-fA-F-]{36})$/,
				);
				if (
					pathname === "/auth/magic-link" &&
					(request.method === "GET" || request.method === "HEAD")
				) {
					try {
						const template = await readFile(
							path.join(server.config.root, "index.html"),
							"utf8",
						);
						const html = await server.transformIndexHtml(request.url || pathname, template);
						response.setHeader("Content-Type", "text/html; charset=utf-8");
						response.setHeader("Referrer-Policy", "no-referrer");
						response.setHeader("Cache-Control", "no-store");
						response.setHeader("Content-Security-Policy", "frame-ancestors 'none'");
						response.end(html);
					} catch (error) {
						next(error);
					}
					return;
				}
				if (pathname === "/app-frame-signin") {
					response.setHeader(
						"Content-Security-Policy",
						"frame-ancestors 'none'",
					);
					next();
					return;
				}
				const appFrame = pathname.startsWith("/embedded/apps/");
				if (!publicMatch && !hmacMatch && !appFrame) {
					next();
					return;
				}

				const apiBase = process.env.API_URL || "http://localhost:8000";
				const policyPath = appFrame
					? "/embed/apps/frame-signin/frame-policy"
					: publicMatch
						? `/embed/forms/public/${encodeURIComponent(publicMatch[1])}/frame-policy`
						: `/embed/forms/hmac/${hmacMatch![1]}/frame-policy`;
				try {
					const policy = await fetch(`${apiBase}${policyPath}`);
					if (!policy.ok) {
						response.statusCode = policy.status;
						response.end("Embed unavailable");
						return;
					}
					const csp = policy.headers.get("content-security-policy");
					if (csp) response.setHeader("Content-Security-Policy", csp);
					if (appFrame) response.setHeader("Referrer-Policy", "same-origin");
					response.setHeader(
						"Cache-Control",
						"no-store, must-revalidate",
					);
					next();
				} catch (error) {
					next(error);
				}
			});
		},
	};
}

// https://vite.dev/config/
export default defineConfig({
	plugins: [
		embeddedFramePolicy(),
		tailwindcss(),
		react(),
		bifrostModuleStubs(),
	],
	resolve: {
		alias: {
			"@": path.resolve(import.meta.dirname, "./src"),
		},
	},
	build: {
		rollupOptions: {
			output: {
				// Vite 8 uses Rolldown, which only supports the function form of `manualChunks`.
				// Each group below is matched by checking if the module id contains `node_modules/<pkg>/`.
				manualChunks: (id) => {
					const chunkGroups: Record<string, string[]> = {
						// React core - always needed
						"react-vendor": [
							"react",
							"react-dom",
							"react-router-dom",
						],

						// Monaco Editor - large dependency, split separately
						monaco: ["monaco-editor", "@monaco-editor/react"],

						// Babel standalone - only for JSX template rendering (used in FormRenderer)
						babel: ["@babel/standalone"],

						// UI framework - Radix UI primitives
						"ui-primitives": [
							"@radix-ui/react-dialog",
							"@radix-ui/react-dropdown-menu",
							"@radix-ui/react-label",
							"@radix-ui/react-slot",
							"@radix-ui/react-tooltip",
							"@radix-ui/react-select",
							"@radix-ui/react-separator",
							"@radix-ui/react-tabs",
							"@radix-ui/react-alert-dialog",
							"@radix-ui/react-popover",
							"@radix-ui/react-checkbox",
							"@radix-ui/react-context-menu",
							"@radix-ui/react-radio-group",
							"@radix-ui/react-switch",
							"@radix-ui/react-toggle",
							"@radix-ui/react-toggle-group",
						],

						// Animation libraries
						animations: [
							"framer-motion",
							"@atlaskit/pragmatic-drag-and-drop",
							"@atlaskit/pragmatic-drag-and-drop-auto-scroll",
						],

						// Data fetching and state
						data: ["@tanstack/react-query", "zustand"],

						// Syntax highlighting
						"syntax-highlighter": ["react-syntax-highlighter"],

						// Forms
						forms: [
							"react-hook-form",
							"@hookform/resolvers",
							"zod",
						],

						// UI Utils
						"ui-utils": [
							"lucide-react",
							"sonner",
							"clsx",
							"tailwind-merge",
							"class-variance-authority",
						],

						// Content rendering
						"content-rendering": [
							"dompurify",
							"react-markdown",
							"date-fns",
							"react-day-picker",
						],
					};

					if (!id.includes("node_modules")) return null;
					for (const [chunkName, packages] of Object.entries(
						chunkGroups,
					)) {
						for (const pkg of packages) {
							if (id.includes(`/node_modules/${pkg}/`))
								return chunkName;
						}
					}
					return null;
				},
			},
		},
		chunkSizeWarningLimit: 3000, // Increase limit - babel-standalone is inherently large (2.9MB) but lazy-loaded only when needed for JSX templates
	},
	optimizeDeps: {
		include: [
			// React core
			"react",
			"react-dom",
			"react-dom/client",
			"react-router-dom",

			// State management
			"zustand",
			"zustand/middleware",
			"zustand/react/shallow",

			// Data fetching
			"@tanstack/react-query",
			"openapi-fetch",
			"openapi-react-query",

			// UI utilities
			"lucide-react",
			"sonner",
			"clsx",
			"tailwind-merge",
			"class-variance-authority",
			"cmdk",

			// Radix UI primitives
			"@radix-ui/react-dialog",
			"@radix-ui/react-dropdown-menu",
			"@radix-ui/react-label",
			"@radix-ui/react-slot",
			"@radix-ui/react-tooltip",
			"@radix-ui/react-select",
			"@radix-ui/react-separator",
			"@radix-ui/react-tabs",
			"@radix-ui/react-alert-dialog",
			"@radix-ui/react-popover",
			"@radix-ui/react-checkbox",
			"@radix-ui/react-context-menu",
			"@radix-ui/react-collapsible",
			"@radix-ui/react-avatar",
			"@radix-ui/react-progress",
			"@radix-ui/react-radio-group",
			"@radix-ui/react-switch",
			"@radix-ui/react-toggle",
			"@radix-ui/react-toggle-group",

			// Animation and drag-drop
			"framer-motion",
			"@atlaskit/pragmatic-drag-and-drop/element/adapter",
			"@atlaskit/pragmatic-drag-and-drop/combine",

			// Content rendering
			"react-markdown",
			"remark-gfm",
			"rehype-raw",
			"react-syntax-highlighter",
			"react-syntax-highlighter/dist/esm/styles/prism",
			"dompurify",
			"date-fns",

			// Charts
			"recharts",

			// Monaco editor
			"@monaco-editor/react",

			// Auth
			"@simplewebauthn/browser",
		],
	},
	server: {
		host: "0.0.0.0",
		port: 3000,
		strictPort: true, // Fail if port is already in use
		// Allow all hosts in development (ngrok, tunnels, etc.)
		allowedHosts: true,
		hmr: {
			// When VITE_HMR_HOST is set (e.g., for ngrok), use WSS on port 443
			// Otherwise, let Vite auto-detect (works for localhost and Docker)
			...(process.env.VITE_HMR_HOST && {
				protocol: "wss",
				host: process.env.VITE_HMR_HOST,
				port: 443,
			}),
		},
		watch: {
			usePolling: true,
			interval: 1000,
		},
		proxy: {
			// Proxy S3 presigned URLs through Vite so the browser can reach local object storage
			"/s3": {
				target:
					process.env.BIFROST_S3_ENDPOINT_URL ||
					"http://seaweedfs:8333",
				changeOrigin: true,
				rewrite: (path) => path.replace(/^\/s3/, ""),
			},
			// Use API_URL env var for Docker (api:8000) or default to localhost:8000 for local dev
			// OAuth discovery endpoints for MCP clients (Claude Desktop)
			"/.well-known": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// MCP OAuth endpoints for external LLM clients
			"/register": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			"/authorize": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			"/token": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Match the protocol path boundary so /mcp-servers stays a frontend route.
			"^/mcp(?:/|\\?|$)": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Proxy API docs (Swagger UI and ReDoc)
			"/docs": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			"/redoc": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Proxy OpenAPI spec for type generation
			"/openapi.json": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Rewrite /api/auth/* to /auth/* since backend auth routes don't have /api prefix
			"/api/auth": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
				rewrite: (path) => path.replace(/^\/api\/auth/, "/auth"),
			},
			// Chat WebSocket streaming endpoint
			"/api/chat": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
				ws: true,
			},
			// The debug worker uses this proxy for both signed file URLs and its control socket.
			"/api/worker-control": {
				target: process.env.WS_URL || "ws://localhost:8000",
				ws: true,
			},
			"/api": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Embed entry point (HMAC-verified iframe loading)
			"^/embed/": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
			},
			// Proxy /auth/* to backend EXCEPT /auth/callback/* which is handled client-side
			"/auth": {
				target: process.env.API_URL || "http://localhost:8000",
				changeOrigin: true,
				bypass: (req) => {
					// Let /auth/callback/* be handled by React Router (client-side)
					if (req.url?.startsWith("/auth/callback")) {
						return req.url;
					}
					return undefined;
				},
			},
			"/ws": {
				target: process.env.WS_URL || "ws://localhost:8000",
				ws: true,
			},
		},
	},
});
