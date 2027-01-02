import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import { SignInForm, type After } from "@/components/account/SignInForm";
import { Shot } from "@/components/common/Shot";
import { SiteHeader } from "@/components/common/SiteHeader";
import { operator } from "@/lib/operator";
import { currentAccount } from "@/lib/session";
import { stepNamed } from "@/lib/signin";

export const metadata: Metadata = {
  title: "Sign in",
  description: "Sign in or create an account to keep your investigations.",
};

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ step?: string; to?: string }>;
}) {
  const query = await searchParams;
  const after: After = query.to === "investigate" ? "/investigate" : "/history";
  if (await currentAccount()) redirect(after);
  const step = stepNamed(query.step);
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      <main id="main" className="gate">
        <div className="box">
          <SignInForm key={step} first={step} after={after} />
          {operator() && (
            <p className="hint legal-note">
              By creating an account you accept the <Link href="/terms">terms</Link>. What we keep is on
              the <Link href="/privacy">privacy page</Link>.
            </p>
          )}
        </div>
        <aside className="side">
          <p>Your account keeps every demo you start, with the report it wrote.</p>
          <Shot
            name="history"
            alt=""
          />
        </aside>
      </main>
    </div>
  );
}
