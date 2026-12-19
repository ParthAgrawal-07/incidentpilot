"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { callApi } from "@/lib/api";

export function SignOutButton({ email }: { email: string }) {
  const router = useRouter();
  const [state, setState] = useState<"ready" | "busy" | "failed">("ready");

  async function signOut() {
    setState("busy");
    const answer = await callApi("/v1/auth/logout", {});
    if (!answer.ok) {
      setState("failed");
      return;
    }
    router.push("/");
    router.refresh();
  }

  return (
    <button type="button" className="link" title={email} disabled={state === "busy"} onClick={signOut}>
      {state === "failed" ? "Could not sign out. Try again" : "Sign out"}
    </button>
  );
}
