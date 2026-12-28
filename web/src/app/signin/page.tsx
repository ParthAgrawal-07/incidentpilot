import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { SignInForm } from "@/components/account/SignInForm";
import { Shot } from "@/components/common/Shot";
import { SiteHeader } from "@/components/common/SiteHeader";
import { currentAccount } from "@/lib/session";
import { stepNamed } from "@/lib/signin";

export const metadata: Metadata = {
  title: "Sign in",
  description: "Sign in or create an account to keep your investigations.",
};

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ step?: string }>;
}) {
  if (await currentAccount()) redirect("/history");
  const step = stepNamed((await searchParams).step);
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      <main id="main" className="gate">
        <div className="box">
          <SignInForm key={step} first={step} />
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
