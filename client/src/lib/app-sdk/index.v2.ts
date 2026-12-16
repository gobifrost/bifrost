/**
 * The installable `bifrost` package surface — the entry the /api/sdk/download
 * endpoint bundles into the npm package a standalone_v2 app depends on.
 *
 * This is intentionally distinct from `index.ts` (the in-client barrel): the
 * in-client `BifrostHeader` imports shadcn `Button` + `cn` via `@/` aliases that
 * don't resolve outside the client project, so this entry re-exports a
 * SELF-CONTAINED header (./bifrost-header) instead. Everything here pulls only
 * peer deps the consuming app already has (react, react-dom, lucide-react) plus
 * type-only `@/lib/v1` imports that esbuild drops.
 */
export { BifrostProvider, useBifrostContext } from "./provider";
export type {
	BifrostContextValue,
	BifrostProviderProps,
	ConnectionPromptRequest,
} from "./provider";

export { BifrostHeader } from "./bifrost-header";
export type {
  BifrostHeaderNav,
  BifrostHeaderProps,
  BifrostNavItem,
  BifrostNavLinkProps,
} from "./bifrost-header";

// Primary workflow hooks — React-Query-shaped (auto-running query + imperative
// mutation). These are what apps should reach for; `useWorkflow` below is the
// low-level building block they wrap.
export { useWorkflowQuery, useWorkflowMutation } from "./use-workflow-hooks";
export type {
  UseWorkflowQueryState,
  UseWorkflowMutationState,
} from "./use-workflow-hooks";

export { useWorkflow } from "./use-workflow";
export { isConnectionRequiredError, type ConnectionRequiredError } from "./connection-error";
export type { UseWorkflowState } from "./use-workflow";

export { useTable } from "./use-table";
export type {
  DocumentFilter,
  FilterValue,
  TableRow,
  UseTableQuery,
} from "./use-table";

export { useInfiniteTable } from "./use-infinite-table";

export { tables, TableAccessDeniedError, TableNotFoundError } from "./tables";
export type {
  DocumentCountByResponse,
  DocumentCountRequest,
  TableChangeEvent,
} from "./tables";

export {
	files,
	FileAccessDeniedError,
	FileNotFoundError,
	FilePolicyError,
} from "./files";
export type {
	FileListMetadataItem,
	FileListOptions,
	FileListResult,
	FileMode,
	FileOptions,
	SignedUrlMethod,
	SignedUrlOptions,
	SignedUrlResult,
} from "./files";

export { useFiles } from "./use-files";

export { useUser, RequireRole } from "./use-user";
export type { BifrostUser, RequireRoleProps } from "./use-user";
export type { UseFilesOptions, UseFilesResult } from "./use-files";

export { useBranding } from "./use-branding";
export type { UseBrandingOptions, UseBrandingResult } from "./use-branding";
export type { BrandingSettings } from "./branding-theme";
export type { BrandPalette, BrandPaletteTheme } from "./brand-palette";

export { useOrganizations } from "./use-organizations";
export type {
	Organization,
	UseOrganizationsOptions,
	UseOrganizationsResult,
} from "./use-organizations";
