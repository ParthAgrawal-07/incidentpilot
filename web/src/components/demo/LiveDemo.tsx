"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { OwnKey } from "@/components/demo/OwnKey";
import { ServiceMap } from "@/components/demo/ServiceMap";
import { callApi } from "@/lib/api";
import { backoff } from "@/lib/backoff";
import { demoView, GROQ_KEY, PRESETS, refusal, runUrl, STAGES } from "@/lib/demo";
import { draft, keepDraft } from "@/lib/draft";
import type { DemoStatus } from "@/lib/types";

const BUSY_POLL_MS = 2500;
const IDLE_POLL_MS = 15000;
const OFFLINE_MOST_MS = 120000;
const OFFLINE =
  "The live demo is offline right now. The recorded investigations below still work.";

export function LiveDemo() {
  const router = useRouter();
  const [status, setStatus] = useState<DemoStatus | null>(null);
  const [offline, setOffline] = useState(false);
  const [asked, setAsked] = useState(0); // how often someone pressed "Try again"
  const [preset, setPreset] = useState<string>(PRESETS[0].id);
  const [mine, setMine] = useState(false);
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState("");
  const [keyOpen, setKeyOpen] = useState(false);
  const [key, setKey] = useState("");
  const [keyWrong, setKeyWrong] = useState("");
  const started = useRef(false);
  const starts = useRef(0);
  const failures = useRef(0);
  const busy = Boolean(status?.current);

  useEffect(() => {
    const before = draft("preset");
    if (PRESETS.some((option) => option.id === before)) setPreset(before);
  }, []);

  const show = useCallback(
    (next: DemoStatus) => {
      setOffline(false);
      setStatus(next);
      if (!next.current) started.current = false;
      else if (next.current.stage !== "resetting") setPreset(next.current.preset);
      setMine(started.current);
      if (started.current && next.current?.run_id) {
        started.current = false;
        router.push(runUrl(next.current.run_id, next.current.preset));
      }
    },
    [router],
  );

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let polling = false;
    async function poll() {
      if (polling || stopped || document.hidden) return;
      polling = true;
      clearTimeout(timer);
      const before = starts.current;
      const answer = await callApi<DemoStatus>("/v1/demo", undefined, AbortSignal.timeout(10000));
      polling = false;
      if (stopped) return;
      failures.current = answer.data ? 0 : failures.current + 1;
      // An answer from before this visitor's own start would say that no demo is running.
      if (before === starts.current) {
        if (answer.data) show(answer.data);
        else setOffline(true);
      }
      if (!document.hidden) {
        const usual = busy ? BUSY_POLL_MS : IDLE_POLL_MS;
        timer = setTimeout(
          poll,
          failures.current ? backoff(failures.current, usual, OFFLINE_MOST_MS) : usual,
        );
      }
    }
    const wake = () => {
      if (document.hidden) clearTimeout(timer);
      else void poll();
    };
    timer = setTimeout(poll, busy ? BUSY_POLL_MS : 0);
    document.addEventListener("visibilitychange", wake);
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", wake);
    };
  }, [show, busy, asked]);

  /** Says it at the key and goes there, once the form takes input again. */
  function markKey(text: string) {
    setKeyWrong(text);
    requestAnimationFrame(() => document.getElementById("groq-key")?.focus());
  }

  async function start(event: FormEvent) {
    event.preventDefault();
    const running = status?.current;
    if (running?.run_id) {
      router.push(runUrl(running.run_id, running.preset));
      return;
    }
    const ownKey = keyOpen ? key.trim() : "";
    if (ownKey && !GROQ_KEY.test(ownKey)) {
      markKey("That does not look like a Groq key. It starts with gsk_.");
      return;
    }
    setSending(true); // shows the first stage at once; a refusal below takes it back
    setMessage("");
    setKeyWrong("");
    const body = ownKey ? { preset, groq_api_key: ownKey } : { preset };
    const answer = await callApi<DemoStatus>("/v1/demo/runs", body);
    setSending(false);
    if (answer.data) {
      setKey(""); // never kept on the page longer than needed
      started.current = true;
      starts.current += 1;
      show(answer.data);
    } else if (answer.status === 409) {
      setMessage("Someone else just started a demo. You can watch it in a moment.");
      const now = await callApi<DemoStatus>("/v1/demo");
      if (now.data) show(now.data);
    } else if (answer.problem === "key-refused") {
      markKey(refusal(answer.status, true));
    } else {
      setMessage(refusal(answer.status, ownKey !== ""));
      if (answer.status === 429 && !ownKey && status?.own_key) setKeyOpen(true);
    }
  }

  const known = status ?? { current: null, own_key: false, error: null };
  const view = sending
    ? demoView({ ...known, current: { preset, stage: "warming_up", run_id: null } }, true)
    : demoView(known, mine);
  const at = STAGES.findIndex((stage) => stage.id === view.stage);
  const service = PRESETS.find((option) => option.id === preset)?.service ?? "";
  return (
    <form id="demo" className="demo" onSubmit={start} aria-labelledby="demo-title">
      <fieldset disabled={view.stage !== null}>
        <legend id="demo-title">What should go wrong?</legend>
        {PRESETS.map((option) => (
          <label key={option.id} className="choice">
            <input
              type="radio"
              name="preset"
              value={option.id}
              checked={preset === option.id}
              onChange={() => {
                setPreset(option.id);
                keepDraft("preset", option.id);
              }}
            />
            <span>
              <b>{option.title}</b>
              {option.symptom}
            </span>
          </label>
        ))}
        <div className="own-key-space">
          {status?.own_key && (
            <OwnKey
              open={keyOpen}
              value={key}
              problem={keyWrong}
              onOpen={setKeyOpen}
              onChange={(value) => {
                setKey(value);
                setKeyWrong("");
              }}
            />
          )}
        </div>
      </fieldset>
      <div className="live">
        <ServiceMap picked={service} stage={view.stage} />
        <ol className="steps">
          {STAGES.map((stage, i) => (
            <li
              key={stage.id}
              className={i < at ? "done" : i === at ? "now" : undefined}
              aria-current={i === at ? "step" : undefined}
            >
              {stage.label}
            </li>
          ))}
        </ol>
        <div className="go">
          <button type="submit" disabled={offline || view.disabled}>
            {view.button}
          </button>
          {offline && (
            <button type="button" className="plain" onClick={() => setAsked((times) => times + 1)}>
              Try again
            </button>
          )}
          <p role="status">
            {offline ? OFFLINE : (!view.stage && message) || view.note}
            {offline && <> <a href="#examples">See recorded reports</a></>}
          </p>
        </div>
      </div>
    </form>
  );
}
