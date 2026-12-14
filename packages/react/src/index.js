// The package entry: everything from one import.
export { Client, FolderhostError } from "./client.js";
export { FolderhostProvider, useFolderhost, usePolling } from "./hooks.js";
export { Approvals, FileTree, Editor, Terminal, ProcessList, AuditLog,
         WorkspacePicker } from "./components.js";
export { Studio } from "./studio.js";
export const version = "1.19.0";
