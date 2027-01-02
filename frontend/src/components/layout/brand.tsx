"use client";

import { createContext, useContext, type ReactNode } from "react";
import Image from "next/image";
import type { Brand } from "@/lib/brand";
import { cn } from "@/lib/utils";

const BrandContext = createContext<Brand | null>(null);

export function BrandProvider({ brand, children }: { brand: Brand; children: ReactNode }) {
  return <BrandContext.Provider value={brand}>{children}</BrandContext.Provider>;
}

/** The product name is always shown beside the logo, so the neutral mark needs no text. */
export function BrandLogo({ className }: { className?: string }) {
  const brand = useContext(BrandContext);
  if (!brand) throw new Error("BrandLogo must be used within BrandProvider"); // i18n-ignore: for developers
  return (
    <Image
      src={brand.logo}
      alt={brand.organization}
      width={480}
      height={354}
      unoptimized
      loading="eager"
      className={cn("w-auto shrink-0 object-contain", className)}
    />
  );
}
