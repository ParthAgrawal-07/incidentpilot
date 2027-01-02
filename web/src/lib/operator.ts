/** Who runs this site, for the privacy, terms and contact pages (ADR-0074). Set on the server by
 *  whoever runs it, after reading the texts. Until all three are there, the pages do not exist. */
export interface Operator {
  name: string;
  email: string;
  /** When the texts were approved, such as 2027-01-31. */
  since: string;
}

type Environment = Record<string, string | undefined>;

export function operator(from: Environment = process.env): Operator | null {
  const name = from.SITE_OPERATOR?.trim();
  const email = from.CONTACT_EMAIL?.trim();
  const since = from.LEGAL_APPROVED_ON?.trim();
  if (!name || !email?.includes("@") || !since || !/^\d{4}-\d{2}-\d{2}$/.test(since)) return null;
  return { name, email, since };
}

/** The address of this site, for the pictures that other sites show with a link to it. */
export function siteAddress(from: Environment = process.env): URL {
  const set = from.SITE_ADDRESS?.trim();
  if (set && URL.canParse(set)) return new URL(set);
  const host = from.VERCEL_PROJECT_PRODUCTION_URL?.trim();
  return new URL(host ? `https://${host}` : "http://localhost:3000");
}
