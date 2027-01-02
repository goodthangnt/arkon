"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";
import { BrandLogo } from "@/components/layout/brand";
import { LanguageSwitch } from "@/components/layout/language-switch";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function LoginPage() {
  const { login } = useAuth();
  const router = useRouter();
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      await login(email, password);
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : t("Sign-in failed"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-background">
      <div className="w-full max-w-md px-6 py-8">
        <div className="bg-card overflow-hidden rounded-xl border border-border shadow-sahara">
          <div aria-hidden className="brand-line" />
          <div className="p-8">
            <div className="text-center mb-8">
              <BrandLogo className="h-24 mx-auto mb-4" />
              <h1 className="text-2xl text-primary mb-1">{t("Knowledge Center")}</h1>
              <p className="text-muted-foreground text-sm">{t("Enterprise AI Control Center")}</p>
            </div>

            <h2 className="text-lg text-foreground mb-5">{t("Sign in")}</h2>

            <form onSubmit={handleSubmit} className="flex flex-col gap-5">
              <div className="flex flex-col gap-2">
                <Label htmlFor="email" className="text-sm font-medium">
                  {t("Email")}
                </Label>
                <Input
                  id="email"
                  type="email"
                  placeholder="name@example.com" // i18n-ignore: example address
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                  autoFocus
                  className="h-10"
                />
              </div>

              <div className="flex flex-col gap-2">
                <Label htmlFor="password" className="text-sm font-medium">
                  {t("Password")}
                </Label>
                <Input
                  id="password"
                  type="password"
                  placeholder={t("Enter password")}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                  className="h-10"
                />
              </div>

              {error && (
                <p role="alert" className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">
                  {error}
                </p>
              )}

              <Button
                type="submit"
                disabled={loading}
                className="h-10 w-full bg-primary hover:bg-primary/90 text-primary-foreground mt-2"
              >
                {loading ? (
                  <span className="flex items-center gap-2">
                    <span className="material-symbols-outlined animate-spin text-base">
                      progress_activity
                    </span>
                    {t("Signing in...")}
                  </span>
                ) : (
                  t("Sign in")
                )}
              </Button>
            </form>
          </div>
        </div>

        <p className="text-center text-xs text-muted-foreground mt-6">
          {t("On-Premise · Internal")}
        </p>
        <LanguageSwitch className="justify-center mt-3" />
      </div>
    </div>
  );
}
