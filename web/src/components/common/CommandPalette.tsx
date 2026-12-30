"use client";

import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { callApi } from "@/lib/api";
import { commands, search, type Command } from "@/lib/commands";
import { runUrl } from "@/lib/demo";
import { pickTheme, themeNamed, type Theme } from "@/lib/theme";
import type { HistoryEntry } from "@/lib/types";
import { useSignOut } from "@/lib/useSignOut";

const asCommand = (run: HistoryEntry): Command => ({
  id: run.run_id,
  group: "Your investigations",
  label: run.finding ? `${run.title}: ${run.finding}` : run.title,
  href: runUrl(run.run_id, run.preset),
});

/** Goes anywhere from the keyboard: Ctrl+K, or Command+K on a Mac (ADR-0070). */
export function CommandPalette({ signedIn }: { signedIn: boolean }) {
  const router = useRouter();
  const { signOut } = useSignOut();
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  const [query, setQuery] = useState("");
  const [at, setAt] = useState(0);
  const [theme, setTheme] = useState<Theme>("dark");
  const [runs, setRuns] = useState<Command[]>([]);

  const all = useMemo(() => [...commands(signedIn, theme), ...runs], [signedIn, theme, runs]);
  const found = useMemo(() => search(all, query), [all, query]);
  const current = found[Math.min(at, found.length - 1)];

  function open() {
    if (dialog.current?.open) return;
    setQuery("");
    setAt(0);
    setTheme(themeNamed(document.documentElement.dataset.theme));
    dialog.current?.showModal();
    if (signedIn) {
      void callApi<HistoryEntry[]>("/v1/account/runs").then(({ data }) => data && setRuns(data.map(asCommand)));
    }
  }
  const latest = useRef(open);
  latest.current = open;

  useEffect(() => {
    function pressed(event: globalThis.KeyboardEvent) {
      const ours = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey;
      if (!ours || event.key.toLowerCase() !== "k") return;
      event.preventDefault(); // some browsers go to their own search box
      if (dialog.current?.open) dialog.current.close();
      else latest.current();
    }
    document.addEventListener("keydown", pressed);
    return () => document.removeEventListener("keydown", pressed);
  }, []);

  function run(command: Command) {
    dialog.current?.close();
    if (command.action === "theme") pickTheme(theme === "dark" ? "light" : "dark");
    else if (command.action === "sign-out") void signOut();
    else if (command.href) router.push(command.href);
  }

  function move(event: KeyboardEvent) {
    const last = found.length - 1;
    const here = Math.min(at, last);
    const to = {
      ArrowDown: here < last ? here + 1 : 0,
      ArrowUp: here > 0 ? here - 1 : last,
    }[event.key];
    if (to !== undefined && last >= 0) {
      event.preventDefault();
      setAt(to);
      document.getElementById(`${id}-${to}`)?.scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter" && current && !event.nativeEvent.isComposing) {
      event.preventDefault();
      run(current);
    }
  }

  return (
    <>
      <button
        type="button"
        className="round"
        aria-label="Search and commands"
        aria-keyshortcuts="Control+K Meta+K"
        data-tip="Search (Ctrl+K)"
        onClick={open}
      >
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <circle cx="10.8" cy="10.8" r="6.3" />
          <path d="m15.6 15.6 4.6 4.6" />
        </svg>
      </button>
      <dialog
        ref={dialog}
        className="palette"
        aria-label="Search and commands"
        onClick={(event) => event.target === dialog.current && dialog.current.close()}
      >
        <input
          role="combobox"
          aria-label="Go to a page, a report or a setting"
          aria-expanded="true"
          aria-controls={`${id}-list`}
          aria-autocomplete="list"
          aria-activedescendant={current ? `${id}-${found.indexOf(current)}` : undefined}
          placeholder="Search pages and reports, or paste an investigation’s id"
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setAt(0);
          }}
          onKeyDown={move}
        />
        <ul id={`${id}-list`} role="listbox" aria-label="Results">
          {found.map((command, i) => (
            <li
              key={command.id}
              id={`${id}-${i}`}
              role="option"
              aria-selected={command === current}
              onMouseMove={() => setAt(i)}
              onClick={() => run(command)}
            >
              <span>{command.label}</span>
              <small>{command.group}</small>
            </li>
          ))}
        </ul>
        <p role="status">{found.length === 0 && "Nothing found."}</p>
      </dialog>
    </>
  );
}
