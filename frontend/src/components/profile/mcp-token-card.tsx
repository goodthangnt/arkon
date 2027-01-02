"use client";

import { useState, useEffect } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n/provider";

export function McpTokenCard() {
  const { t } = useI18n();
  const [token, setToken] = useState<string | null>(null);
  const [hasToken, setHasToken] = useState(false);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);

  // Check if user already has a token on mount
  useEffect(() => {
    api<{ has_token: boolean }>("/api/my/mcp-token/status")
      .then((data) => setHasToken(data.has_token))
      .catch(() => {});
  }, []);

  const handleGenerate = async () => {
    setLoading(true);
    try {
      const data = await api<{ token: string }>("/api/my/mcp-token", {
        method: "POST",
      });
      setToken(data.token);
      setHasToken(true);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("Failed"));
    } finally {
      setLoading(false);
    }
  };

  const handleRevoke = async () => {
    if (!confirm(t("Revoke your MCP token? Claude Desktop will disconnect."))) return;
    try {
      await api("/api/my/mcp-token", { method: "DELETE" });
      setToken(null);
      setHasToken(false);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("Failed"));
    }
  };

  const handleCopy = () => {
    if (!token) return;
    navigator.clipboard.writeText(token);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="bg-surface-variant rounded-xl p-6 border border-border">
      <div className="flex items-center gap-3 mb-3">
        <span className="material-symbols-outlined text-primary">vpn_key</span>
        <div>
          <h3 className="text-lg font-semibold text-foreground">
            {t("MCP Token")}
          </h3>
          <p className="text-xs text-muted-foreground">
            {t("Connect your Claude Desktop to the Knowledge Center")}
          </p>
        </div>
      </div>

      {token ? (
        /* Token was just generated — show it */
        <div className="flex flex-col gap-3">
          <div className="bg-foreground rounded-lg p-3 font-mono text-xs text-background break-all">
            {token}
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={handleCopy}>
              <span className="material-symbols-outlined text-sm mr-1">
                {copied ? "check" : "content_copy"}
              </span>
              {copied ? t("Copied!") : t("Copy Token")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={handleRevoke}
              className="text-destructive hover:text-destructive"
            >
              <span className="material-symbols-outlined text-sm mr-1">
                vpn_key_off
              </span>
              {t("Revoke")}
            </Button>
          </div>
        </div>
      ) : hasToken ? (
        /* User has a token but we don't show the value (security) */
        <div className="flex flex-col gap-3">
          <div className="flex items-center gap-2 text-sm text-green-700 bg-green-50 px-4 py-3 rounded-lg border border-green-200">
            <span className="material-symbols-outlined text-base">check_circle</span>
            <span>{t("MCP Token is active. Your token was shown when generated — it cannot be retrieved again for security.")}</span>
          </div>
          <div className="flex gap-2">
            <Button
              onClick={handleGenerate}
              disabled={loading}
              variant="outline"
              size="sm"
            >
              <span className="material-symbols-outlined text-sm mr-1">refresh</span>
              {loading ? t("Regenerating...") : t("Regenerate Token")}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={handleRevoke}
              className="text-destructive hover:text-destructive"
            >
              <span className="material-symbols-outlined text-sm mr-1">
                vpn_key_off
              </span>
              {t("Revoke")}
            </Button>
          </div>
        </div>
      ) : (
        /* No token at all */
        <Button
          onClick={handleGenerate}
          disabled={loading}
          className="bg-primary text-primary-foreground hover:bg-primary/90"
        >
          {loading ? t("Generating...") : t("Generate MCP Token")}
        </Button>
      )}
    </div>
  );
}
