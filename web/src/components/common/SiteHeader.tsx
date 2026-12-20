import Link from "next/link";

import { SignOutButton } from "@/components/account/SignOutButton";
import { currentAccount } from "@/lib/session";

export async function SiteHeader() {
  const account = await currentAccount();
  return (
    <header className="top wrap">
      <Link className="brand" href="/">
        <svg width="30" height="30" viewBox="0 0 32 32" fill="none" aria-hidden="true">
          <rect width="32" height="32" rx="8" fill="currentColor" />
          <path d="M5 20h8l3-11 4 14 2-3h5" stroke="var(--canvas)" strokeWidth="2.4"
            strokeLinejoin="round" strokeLinecap="round" />
        </svg>
        IncidentPilot
      </Link>
      <nav aria-label="Main">
        <Link href="/#demo">Live demo</Link>
        <Link href="/#features">Features</Link>
        <Link href="/#examples">Examples</Link>
        <Link href="/#self-host">Self-host</Link>
      </nav>
      <div className="who">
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
