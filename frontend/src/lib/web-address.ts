/** The address if a browser opens it as a page, else null. `javascript:` would run as this site. */
export function webAddress(url: string | null | undefined): string | null {
  return url && /^https?:\/\//i.test(url) ? url : null;
}
