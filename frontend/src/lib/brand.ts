/** The organization that runs this installation. Read on the server at run time. */
export type Brand = { organization: string; logo: string; icon: string };

export function getBrand(): Brand {
  const organization = (process.env.ARKON_BRAND_NAME ?? "").trim();
  return organization
    ? { organization, logo: "/brand/logo.png", icon: "/brand/icon.png" }
    : { organization: "", logo: "/logo.svg", icon: "/logo.svg" };
}
