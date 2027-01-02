import { cookies } from "next/headers";
import Link from "next/link";

import { SignOutButton } from "@/components/account/SignOutButton";
import { CommandPalette } from "@/components/common/CommandPalette";
import { ThemeSwitch } from "@/components/common/ThemeSwitch";
import { currentAccount, whatIsOn } from "@/lib/session";
import { THEME_COOKIE, themeNamed } from "@/lib/theme";

/** ``skipTo``: where the link for keyboards goes, or nothing when the page has its own. */
export async function SiteHeader({ skipTo }: { skipTo?: string }) {
  const [account, site] = await Promise.all([currentAccount(), whatIsOn()]);
  const theme = themeNamed((await cookies()).get(THEME_COOKIE)?.value);
  return (
    <header className="top wrap">
      {skipTo && <a className="skip" href={skipTo}>Skip to the content</a>}
      <Link className="brand" href="/">
        <svg width="30" height="30" viewBox="0 0 32 32" fill="none" aria-hidden="true">
          <rect width="32" height="32" rx="8" fill="currentColor" />
          <path d="M5 20h8l3-11 4 14 2-3h5" stroke="var(--canvas)" strokeWidth="2.4"
            strokeLinejoin="round" strokeLinecap="round" />
        </svg>
        IncidentPilot
      </Link>
      <nav aria-label="Main">
        {site.own_incidents && <Link href="/investigate">Investigate</Link>}
        <Link href="/#demo">Live demo</Link>
        <Link href="/#features">Features</Link>
        <Link href="/#examples">Examples</Link>
        <Link href="/#self-host">Self-host</Link>
      </nav>
      <div className="who">
        <CommandPalette signedIn={account !== null} />
        <ThemeSwitch first={theme} />
        {account ? (
          <>
            <Link href="/history">Your investigations</Link>
            <SignOutButton email={account.email} />
          </>
        ) : (
          <>
            <Link href="/signin">Sign in</Link>
            <Link className="button" href="/signin?step=signup">
              Create account
            </Link>
          </>
        )}
      </div>
    </header>
  );
}
