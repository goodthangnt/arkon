/**
 * Links between wiki pages in Markdown: `[[slug]]` or `[[slug|text]]`.
 *
 * The server replaces links to pages that the reader may not see, or that do not
 * exist, by `[[restricted/<token>]]`. Saving the text puts the link back, as long
 * as the marker is still there.
 */

const RESTRICTED = /\[\[restricted\/[^\]]*\]\]/g;

export const RESTRICTED_HREF = "/wiki/restricted/";

export const hasRestrictedLinks = (text: string) => text.search(RESTRICTED) >= 0;

/** For plain text such as summaries, where the marker would only confuse. */
export const hideRestrictedLinks = (text: string) => text.replace(RESTRICTED, "…");

/** The links as ordinary Markdown links. */
export function preprocessWikilinks(md: string): string {
  return md
    .replace(RESTRICTED, `[…](${RESTRICTED_HREF})`)
    .replace(/\[\[([^\]|]+)\|((?:(?!\]\]|\[\[)[\s\S])+)\]\]/g, "[$2](/wiki/$1)")
    .replace(/\[\[([^\]]+)\]\]/g, "[$1](/wiki/$1)");
}
