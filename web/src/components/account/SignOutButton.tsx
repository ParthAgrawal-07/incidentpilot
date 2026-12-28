"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { callApi } from "@/lib/api";
import { forgetOlder } from "@/lib/olderRuns";
import { toast } from "@/lib/toast";

export function SignOutButton({ email }: { email: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  async function signOut() {
    setBusy(true);
    const answer = await callApi("/v1/auth/logout", {});
    if (!answer.ok) {
      setBusy(false);
      toast("You are still signed in. The server did not answer, so try again.", { bad: true });
      return;
    }
    forgetOlder();
    toast("You are signed out.");
    router.push("/");
    router.refresh();
  }

  return (
    <button type="button" className="link" title={email} disabled={busy} onClick={signOut}>
      Sign out
    </button>
  );
}
