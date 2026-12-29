"use client";

import { useRef, useState } from "react";

import { LocalTime } from "@/components/common/LocalTime";
import { callApi } from "@/lib/api";
import { toast } from "@/lib/toast";
import type { Device } from "@/lib/types";

const nameOf = (device: Device) => device.name || "Unknown device";

/** Where the person is signed in, read when someone opens it (ADR-0068). */
export function Devices() {
  const list = useRef<HTMLUListElement>(null);
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  async function load() {
    const answer = await callApi<Device[]>("/v1/account/devices");
    setFailed(!answer.ok);
    if (answer.data) setDevices(answer.data);
  }

  async function signOut(path: string, body: object, gone: (device: Device) => boolean, said: string) {
    if (busy) return;
    setBusy(true);
    const answer = await callApi(path, body);
    setBusy(false);
    // Not listed: it signed out by itself in the meantime, which is what was asked for.
    if (!answer.ok && answer.problem !== "device-not-listed") {
      toast("Nothing was signed out. The server did not answer, so try again.", { bad: true });
      return;
    }
    setDevices((held) => held?.filter((device) => !gone(device)) ?? null);
    list.current?.focus(); // the pressed button is gone
    toast(said);
  }

  const others = devices?.some((device) => !device.current);
  return (
    <details className="second-step" onToggle={(event) => event.currentTarget.open && void load()}>
      <summary>Signed-in devices</summary>
      <p className="lead">
        Sign out any device that you do not know, then change your password with “Forgot password?” on
        the sign-in page.
      </p>
      {failed ? (
        <p role="status">
          The list could not load.{" "}
          <button type="button" className="link" onClick={() => void load()}>
            Try again
          </button>
        </p>
      ) : (
        devices === null && <p role="status">Loading…</p>
      )}
      <ul ref={list} className="devices" tabIndex={-1} aria-label="Signed-in devices">
        {devices?.map((device) => (
          <li key={device.id}>
            <div>
              <b>{nameOf(device)}</b>
              <br />
              <span>
                {device.current ? (
                  "This device"
                ) : (
                  <>
                    Last used <LocalTime at={device.last_seen_at} show="both" />
                  </>
                )}
              </span>
            </div>
            {!device.current && (
              <button
                type="button"
                className="link"
                aria-label={`Sign out ${nameOf(device)}`}
                disabled={busy}
                onClick={() =>
                  void signOut(
                    "/v1/account/devices/remove",
                    { device_id: device.id },
                    (one) => one.id === device.id,
                    `${nameOf(device)} is signed out.`,
                  )
                }
              >
                Sign out
              </button>
            )}
          </li>
        ))}
      </ul>
      {others && (
        <button
          type="button"
          className="plain"
          disabled={busy}
          onClick={() =>
            void signOut(
              "/v1/account/devices/remove-others",
              {},
              (one) => !one.current,
              "You are signed out everywhere but here.",
            )
          }
        >
          Sign out everywhere else
        </button>
      )}
    </details>
  );
}
