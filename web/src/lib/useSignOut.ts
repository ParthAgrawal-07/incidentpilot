"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { callApi } from "./api";
import { forgetOlder } from "./olderRuns";
import { toast } from "./toast";

/** Signs out and goes to the front page, or says why not. */
export function useSignOut(): { busy: boolean; signOut: () => Promise<void> } {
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

  return { busy, signOut };
}
