import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { WikiScope } from "@/types/wiki";

/** The scopes a person can open: departments with access, and for admins "Global". Null while loading. */
export function useWikiScopes(): WikiScope[] | null {
  const [scopes, setScopes] = useState<WikiScope[] | null>(null);
  useEffect(() => {
    api<WikiScope[]>("/api/wiki/my-scopes").then(setScopes).catch(() => setScopes([]));
  }, []);
  return scopes;
}

/** The address part that selects a scope in requests to the server. */
export function scopeQuery(scope: { scope_type?: string; scope_id?: string | null }): string {
  return scope.scope_id
    ? `scope_type=${scope.scope_type}&scope_id=${scope.scope_id}`
    : `scope_type=${scope.scope_type ?? "global"}`;
}
