import Link from "next/link";
import { getI18n } from "@/lib/i18n/server";

export default async function NotFound() {
  const { t } = await getI18n();
  return (
    <main className="min-h-screen flex flex-col items-center justify-center gap-4 bg-background px-6 text-center">
      <h1 className="text-3xl text-foreground">{t("Page not found")}</h1>
      <p className="text-sm text-muted-foreground">{t("This address does not exist, or the page was removed.")}</p>
      <Link href="/" className="text-sm font-medium text-primary hover:underline">{t("Go to the home page")}</Link>
    </main>
  );
}
