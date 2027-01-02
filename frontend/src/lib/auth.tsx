"use client";

import {
  createContext,
  useContext,
  useEffect,
  useState,
  useCallback,
  type ReactNode,
} from "react";
import { api, setToken, clearToken, ApiError } from "@/lib/api";
import { canAddDocuments, canUploadAnywhere, type AccessUser } from "@/lib/access";
import { documentUploads } from "@/lib/document-uploads";
import { clearWikiPages } from "@/lib/use-wiki-pages";

export type User = AccessUser & {
  id: string;
  name: string;
  email: string;
  /** Where the person works. Information only, it gives no access. */
  department_names: string[];
};

type AuthState = {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void;
  refresh: () => Promise<void>;
  isAdmin: boolean;
  /** An admin, or a knowledge manager who may upload somewhere. */
  canManage: boolean;
  /** Like `canManage`, and also a contributor, whose documents wait for an approval. */
  canAddDocument: boolean;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      setUser(await api<User>("/api/auth/me"));
    } catch (err) {
      // Without an answer from the server the person stays signed in
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setUser(null);
        clearToken();
        clearWikiPages();
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const token = localStorage.getItem("arkon_token");
    if (token) {
      refresh();
    } else {
      setLoading(false);
    }
  }, [refresh]);

  const login = async (email: string, password: string) => {
    const data = await api<{ access_token: string; user: User }>(
      "/api/auth/login",
      {
        method: "POST",
        body: { email, password },
      }
    );
    // Files picked by the previous person must not be uploaded under this account
    documentUploads.reset();
    setToken(data.access_token);
    clearWikiPages();
    setUser(data.user);
  };

  const logout = () => {
    documentUploads.reset();
    clearToken();
    clearWikiPages();
    setUser(null);
  };

  const isAdmin = user?.role === "admin";
  const canManage = !!user && canUploadAnywhere(user);
  const canAddDocument = !!user && canAddDocuments(user);

  return (
    <AuthContext.Provider
      value={{ user, loading, login, logout, refresh, isAdmin, canManage, canAddDocument }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider"); // i18n-ignore: for developers
  return ctx;
}
