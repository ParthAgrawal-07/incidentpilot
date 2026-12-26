import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import { DeleteAccount } from "@/components/account/DeleteAccount";
import { HistoryList } from "@/components/account/HistoryList";
import { SiteHeader } from "@/components/common/SiteHeader";
import { history } from "@/lib/session";

export const metadata: Metadata = {
  title: "Your investigations",
  robots: { index: false },
};

export default async function HistoryPage() {
  const page = await history();
  if (page === null) redirect("/signin");
  const { runs, older } = page;
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader />
      </div>
      <main className="wrap history">
        <div className="head">
          <h1>Your investigations</h1>
          <Link className="button" href="/#demo">
            Run a live demo
          </Link>
        </div>
        {runs.length > 0 ? (
          <>
            <p className="lead">Newest first. Open one to read its report.</p>
            <HistoryList runs={runs} older={older} />
          </>
        ) : (
          <div className="empty">
            <h2>Nothing here yet</h2>
            <p className="lead">
              Start a live demo while you are signed in. Its report appears here as soon as the
              investigation begins.
            </p>
            <Link className="button" href="/#demo">
              Run a live demo
            </Link>
          </div>
        )}
        <DeleteAccount />
      </main>
    </div>
  );
}
