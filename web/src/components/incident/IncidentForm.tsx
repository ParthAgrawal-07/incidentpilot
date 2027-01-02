"use client";

import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState, type DragEvent, type FormEvent } from "react";
import { flushSync } from "react-dom";

import { Field } from "@/components/common/Field";
import { callApi } from "@/lib/api";
import type { Plan } from "@/lib/types";
import {
  body, check, EMPTY, example, FIELDS, fit, localMinute, MOST, refused, type Incident, type Wrong,
} from "@/lib/incident";

/** Of a larger file, the rest is not read. */
const LARGEST_FILE = 30_000_000;

/** What stands under "More that helps", which is closed at first. */
const MORE: readonly (keyof Incident)[] = ["metrics", "changes", "calls", "summary"];

interface PasteProps {
  name: "logs" | "metrics" | "changes";
  label: string;
  hint: string;
  rows: number;
  value: string;
  problem?: string;
  onChange: (value: string) => void;
}

/** A large text field that can also be filled from a file. The file is read in the browser. */
function Paste({ name, label, hint, rows, value, problem, onChange }: PasteProps) {
  const id = useId();
  const file = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [said, setSaid] = useState("");

  async function read(picked: File | undefined) {
    if (!picked) return;
    const all = await picked.slice(0, LARGEST_FILE).text();
    // Which part of a table or a list of changes matters is not ours to guess.
    const { text, cut } = name === "logs" ? fit(all, MOST.logs) : { text: all, cut: false };
    setSaid(cut ? `${picked.name} is long, so this is the part around its first error.` : `Read from ${picked.name}.`);
    onChange(text);
  }

  const drop = {
    onDragOver: (event: DragEvent) => {
      event.preventDefault();
      setOver(true);
    },
    onDragLeave: () => setOver(false),
    onDrop: (event: DragEvent) => {
      event.preventDefault();
      setOver(false);
      void read(event.dataTransfer.files[0]);
    },
  };

  return (
    <div className={over ? "field paste over" : "field paste"} {...drop}>
      <div className="paste-head">
        <label htmlFor={id}>{label}</label>
        <button
          type="button"
          className={name === "logs" ? "button" : "link"}
          onClick={() => file.current?.click()}
        >
          Add a file<span className="away"> for {label.toLowerCase()}</span>
        </button>
        <input
          ref={file}
          type="file"
          hidden
          accept=".log,.txt,.csv,.tsv,.json,.jsonl,text/*"
          onChange={(event) => {
            void read(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
      </div>
      <textarea
        id={id}
        name={name}
        rows={rows}
        spellCheck={false}
        autoComplete="off"
        value={value}
        placeholder={name === "logs" ? "Drop a file here, or paste the lines" : undefined}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-hint ${id}-wrong` : `${id}-hint`}
        onChange={(event) => onChange(event.target.value)}
      />
      <p className="said" role="status">{said}</p>
      <small id={`${id}-hint`}>{hint}</small>
      {problem && (
        <p id={`${id}-wrong`} className="wrong">
          {problem}
        </p>
      )}
    </div>
  );
}

/** Starts an investigation of someone's own incident (ADR-0072). Nothing typed here is stored in the
 *  browser: logs and keys should not outlive the page. */
export function IncidentForm({ plan = null }: { plan?: Plan | null }) {
  /** Today's free ones were all taken, so this one needs a key after all. */
  const [taken, setTaken] = useState(false);
  const [more, setMore] = useState(false);
  const keyNeeded = plan?.key_needed ?? true;
  const asksKey = keyNeeded || taken;
  const router = useRouter();
  const form = useRef<HTMLFormElement>(null);
  const [typed, setTyped] = useState<Incident>(EMPTY);
  const [wrong, setWrong] = useState<Wrong>({});
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  // In the browser only: the server does not know the visitor's time zone.
  useEffect(() => {
    setTyped((now) => (now.started ? now : { ...now, started: localMinute(new Date()) }));
  }, []);

  const change = (name: keyof Incident, value: string) => {
    setTyped((now) => ({ ...now, [name]: value }));
    setWrong((now) => ({ ...now, [name]: undefined, ...(name === "metrics" ? { logs: undefined } : {}) }));
  };
  const field = (name: keyof Incident) => ({
    name,
    value: typed[name],
    problem: wrong[name],
    onChange: (event: { target: { value: string } }) => change(name, event.target.value),
  });
  const paste = (name: PasteProps["name"]) => ({
    name,
    value: typed[name],
    problem: wrong[name],
    onChange: (value: string) => change(name, value),
  });

  function mark(found: Wrong): boolean {
    setWrong(found);
    const first = FIELDS.find((name) => found[name]);
    if (!first) return false;
    // A closed part cannot take the focus.
    if (MORE.includes(first)) flushSync(() => setMore(true));
    form.current?.querySelector<HTMLElement>(`[name=${first}]`)?.focus();
    return true;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setMessage("");
    if (mark(check(typed, keyNeeded))) return;
    setBusy(true);
    const answer = await callApi<{ run_id: string }>("/v1/account/incidents", body(typed));
    if (answer.data) {
      router.push(`/run?run=${encodeURIComponent(answer.data.run_id)}`);
      return;
    }
    setBusy(false);
    if (answer.problem === "free-taken") setTaken(true);
    const { wrong: found, text } = refused(answer.status, answer.problem, answer.fields);
    if (!mark(found)) setMessage(text);
  }

  return (
    <form ref={form} className="form incident" noValidate onSubmit={submit}>
      <p className="lead">
        {plan?.free
          ? "Your first investigation is free. Add your log file and say what went wrong. No log at hand? "
          : "New here? "}
        <button type="button" className="link" onClick={() => {
          setTyped((now) => ({ ...example(new Date()), key: now.key }));
          setWrong({});
        }}>
          Fill in an example incident
        </button>
      </p>
      <fieldset>
        <legend>Your log file</legend>
        <Paste
          label="Logs"
          rows={8}
          hint="Plain text or JSON lines, from around the time it began. Times without a zone are read as UTC. Name the service on each line if you can."
          {...paste("logs")}
        />
      </fieldset>
      <fieldset>
        <legend>What happened</legend>
        <Field label="What went wrong" placeholder="Checkout returns errors" maxLength={100} {...field("title")} />
        <div className="two">
          <Field label="Service in trouble" placeholder="checkout" maxLength={60} {...field("service")} />
          <Field label="When it began" type="datetime-local" hint="In your own time zone." {...field("started")} />
        </div>
      </fieldset>
      <details open={more} onToggle={(event) => setMore(event.currentTarget.open)}>
        <summary>More that helps (optional)</summary>
        <div className="more">
          <Paste
            label="Metrics"
            rows={5}
            hint="A table with the time in the first column and one metric in each other column, such as a CSV from Grafana."
            {...paste("metrics")}
          />
          <Paste
            label="Recent changes"
            rows={4}
            hint="The output of git log, or one deploy or setting on each line."
            {...paste("changes")}
          />
          <Field
            label="Services it calls"
            placeholder="payments, inventory"
            hint="One of them may be the real cause. Separate them with commas."
            {...field("calls")}
          />
          <Field label="Anything else you noticed" maxLength={1000} {...field("summary")} />
        </div>
      </details>
      {asksKey && (<fieldset>
        <legend>Your Groq key{taken && " (optional)"}</legend>
        <Field
          label="Groq API key"
          type="password"
          autoComplete="off"
          placeholder="gsk_…"
          hint={
            <>
              It pays for this investigation, usually about one US cent, and the free plan is enough.{" "}
              <a href="https://console.groq.com/keys" target="_blank" rel="noopener">
                Create a key
              </a>
            </>
          }
          {...field("key")}
        />
      </fieldset>)}
      <ul className="promises">
        <li>Only you can open the report.</li>
        <li>
          What you paste{asksKey ? " and your key are" : " is"} encrypted, and deleted when the investigation
          ends.
        </li>
        <li>
          Passwords, keys, email addresses and card numbers that we recognise are removed before the AI model,
          which Groq runs, reads a line. Take out anything else that should not leave your company.
        </li>
        <li>The report keeps the lines it read, until you delete your account.</li>
      </ul>
      <p className="say bad" role="alert">
        {message}
      </p>
      <div className="send">
        <button type="submit" disabled={busy}>
          {busy ? "Starting" : "Investigate"}
        </button>
        {plan && !plan.free && <p>{`${plan.used} of ${plan.per_month} investigations used this month.`}</p>}
      </div>
    </form>
  );
}
