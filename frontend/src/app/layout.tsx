import type { Metadata } from "next";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BrandProvider } from "@/components/layout/brand";
import { AuthProvider } from "@/lib/auth";
import { getBrand } from "@/lib/brand";
import { I18nProvider } from "@/lib/i18n/provider";
import { getI18n } from "@/lib/i18n/server";
import "./globals.css";

export async function generateMetadata(): Promise<Metadata> {
  const { t } = await getI18n();
  const brand = getBrand();
  return {
    title: [brand.organization, t("Knowledge Center")].filter(Boolean).join(" - "),
    description: t("Centralized knowledge management and access control for Claude ecosystem"),
    icons: { icon: brand.icon },
  };
}

export default async function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { language } = await getI18n();
  const brand = getBrand();
  return (
    <html lang={language}>
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          rel="stylesheet"
          href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700&family=Manrope:wght@200..800&display=swap"
        />
        <link
          rel="stylesheet"
          href="https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:wght,FILL@100..700,0..1&display=swap"
        />
      </head>
      <body>
        <I18nProvider language={language}>
          <BrandProvider brand={brand}>
            <AuthProvider>
              <TooltipProvider>{children}</TooltipProvider>
            </AuthProvider>
          </BrandProvider>
        </I18nProvider>
      </body>
    </html>
  );
}
