/** A GitHub issue or pull request address (mirrors `GITHUB_LINK`, packages/engine/src/issues.ts). */
const GITHUB_LINK = /^https:\/\/(?:www\.)?github\.com\/[^/\s]+\/([^/\s]+)\/(?:issues|pull)\/(\d+)(?:[/?#]\S*)?$/;

export const isGithubLink = (url: string) => GITHUB_LINK.test(url);

/** A link the wiki's GitHub import reads (the route's rule): https on github.com or raw.githubusercontent.com. */
export function isGithubSourceLink(text: string): boolean {
  try {
    const url = new URL(text);
    return url.protocol === "https:" && ["github.com", "raw.githubusercontent.com"].includes(url.hostname);
  } catch {
    return false;
  }
}

/**
 * What a GitHub link names, as a dropped folder's name does: the linked folder or file, and the
 * repository for a link to the repository itself or to one of its branches (never the branch).
 */
export function githubRoot(link: string): string | null {
  const parts = new URL(link).pathname.split("/").filter(Boolean);
  const repository = parts.length === 2 || (parts.length === 4 && (parts[2] === "tree" || parts[2] === "blob"));
  const name = repository ? parts[1] : parts.at(-1);
  return name ? decodeURIComponent(name) : null;
}

/** What a task's chip says for its link: `repo#12`. */
export function githubLinkLabel(url: string) {
  const m = GITHUB_LINK.exec(url);
  return m ? `${m[1]}#${m[2]}` : url;
}
