import { cookies } from "next/headers";
import { LANGUAGE_COOKIE } from "@/lib/i18n/core";

/** Set by the server because some browsers shorten the life of cookies written by scripts. */
export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  const language = body?.language;
  if (language !== "vi" && language !== "en") {
    return Response.json({ detail: "Unknown language" }, { status: 400 }); // i18n-ignore: never shown
  }
  (await cookies()).set(LANGUAGE_COOKIE, language, {
    path: "/", maxAge: 365 * 24 * 3600, sameSite: "lax", httpOnly: true,
  });
  return Response.json({ language });
}
