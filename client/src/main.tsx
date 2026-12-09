import { isMagicLinkEntry, magicLinkCredential } from "./lib/magic-link-entry";
import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "@/components/ui/sonner";
import "./index.css";
import App from "./App.tsx";
import { queryClient } from "./lib/queryClient";
import { setRefusedChangeListener } from "./lib/api-client";
import { invalidateAuthorization } from "./lib/authorization";
import { ThemeProvider } from "./contexts/ThemeContext";
import { OrgScopeProvider } from "./contexts/OrgScopeContext";
import { OrgScopeQueryInvalidator } from "./components/OrgScopeQueryInvalidator";
import { configureMonaco } from "./lib/monaco-setup";
import { initReactShim } from "./lib/esm-react-shim";
import { handleVitePreloadError } from "@/lib/preload-error-handler";

// After a deploy, hashed JS chunks vanish and dynamic imports for old chunk
// names start 404'ing. Vite emits `vite:preloadError` for those — reload once
// to pull the fresh bundle, with a sessionStorage guard so a chronically
// broken deploy can't trap the user in a reload loop.
window.addEventListener("vite:preloadError", handleVitePreloadError);

// Expose platform React via import map so esm.sh packages use the same instance
initReactShim();

// A refused change means the UI offered something the server no longer
// allows: refetch the caller's authorization so the UI corrects itself.
setRefusedChangeListener(() => void invalidateAuthorization(queryClient));

// Configure Monaco's local ESM API and Vite worker routes before React renders.
configureMonaco();

const MagicLink = lazy(() =>
	import("@/pages/MagicLink").then((module) => ({
		default: module.MagicLink,
	})),
);

createRoot(document.getElementById("root")!).render(
	<StrictMode>
		<ThemeProvider>
			<QueryClientProvider client={queryClient}>
				{isMagicLinkEntry ? (
					<OrgScopeProvider>
						<Suspense>
							<MagicLink token={magicLinkCredential} />
						</Suspense>
					</OrgScopeProvider>
				) : (
					<>
						<OrgScopeQueryInvalidator />
						<App />
					</>
				)}
				<Toaster />
			</QueryClientProvider>
		</ThemeProvider>
	</StrictMode>,
);
