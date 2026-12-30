import { useSyncExternalStore } from "react";
import { ApiError, apiUpload } from "@/lib/api";
import { createUploadQueue, EMPTY_STATE } from "@/lib/upload-queue";

/** User id from the session token, which every tab of the portal shares. */
function currentUser(): string | null {
  try {
    const payload = (localStorage.getItem("arkon_token") ?? "").split(".")[1];
    return JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))).sub ?? null;
  } catch {
    return null;
  }
}

export const documentUploads = createUploadQueue(async (item, settings) => {
  const formData = new FormData();
  formData.append("file", item.file);
  formData.append("upload_id", item.id);
  if (settings.typeId) formData.append("knowledge_type_id", settings.typeId);
  if (settings.departmentIds.length > 0) {
    formData.append("department_ids", settings.departmentIds.join(","));
  }
  formData.append("scope_type", settings.scopeType);
  if (settings.scopeType !== "global" && settings.scopeId) {
    formData.append("scope_id", settings.scopeId);
  }
  if (settings.keepVerbatim) formData.append("preserve_verbatim", "true");
  let source: { status: string };
  try {
    source = await apiUpload<{ status: string }>("/api/sources/upload", formData);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      throw new ApiError(401, "Your session has expired. Sign in again in another tab, then retry here.");
    }
    throw err;
  }
  if (source.status === "error") {
    throw new ApiError(409, "The file was stored, but processing it failed. See this document in the list.");
  }
}, currentUser);

export function useDocumentUploads() {
  return useSyncExternalStore(
    documentUploads.subscribe, documentUploads.getState, () => EMPTY_STATE,
  );
}
