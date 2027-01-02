"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n/provider";

export function McpConnectionCard() {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);

  const configSnippet = `{
  "mcpServers": {
    "arkon": {
      "url": "${typeof window !== "undefined" ? window.location.origin : "https://your-server"}/mcp",
      "headers": {
        "Authorization": "Bearer <your-mcp-token>"
      }
    }
  }
}`;

  const handleCopy = () => {
    navigator.clipboard.writeText(configSnippet);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="bg-surface-variant rounded-xl p-6 border border-border">
      <h3 className="text-xl tracking-tight text-foreground mb-2">
        {t("MCP Connection")}
      </h3>
      <p className="text-xs text-muted-foreground mb-4">
        {t("Connect Claude Desktop to the Knowledge Center with this config snippet.")}
      </p>

      <div className="bg-foreground rounded-lg p-4 font-mono text-xs text-background overflow-x-auto">
        <pre>{configSnippet}</pre>
      </div>

      <Button
        variant="ghost"
        size="sm"
        onClick={handleCopy}
        className="mt-3 text-primary hover:text-primary/90 text-xs"
      >
        <span className="material-symbols-outlined text-sm mr-1">
          {copied ? "check" : "content_copy"}
        </span>
        {copied ? t("Copied!") : t("Copy Config")}
      </Button>
    </div>
  );
}
