/**
 * Modular File Tree Component
 *
 * A reusable file tree that works with different backends through
 * dependency injection. Use this instead of hardcoded implementations.
 *
 * Usage:
 *
 * // For workspace files (code editor)
 * import { WorkspaceFileTree } from '@/components/file-tree';
 *
 * <WorkspaceFileTree />
 *
 * // For app code files (app builder)
 * import { FileTree, createAppCodeOperations, appCodeIconResolver } from '@/components/file-tree';
 *
 * const operations = createAppCodeOperations(appId);
 * <FileTree
 *   operations={operations}
 *   iconResolver={appCodeIconResolver}
 * />
 */

// Main component
export { FileTree } from "./FileTree";

// Workspace-specific component (for code editor)
export { WorkspaceFileTree } from "./WorkspaceFileTree";

export type { FileNode } from "./types";
export { validateAppCodePath } from "./validation";
export { appCodeIconResolver } from "./icons";

export { createAppCodeOperations } from "./adapters/appCodeOperations";
