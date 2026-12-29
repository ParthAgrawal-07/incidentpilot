"use client";

import { useSignOut } from "@/lib/useSignOut";

export function SignOutButton({ email }: { email: string }) {
  const { busy, signOut } = useSignOut();
  return (
    <button type="button" className="link" title={email} disabled={busy} onClick={() => void signOut()}>
      Sign out
    </button>
  );
}
