import answers from "@/data/examples/answers.json";
import chargesFail from "@/data/examples/charges-fail.json";
import index from "@/data/examples/index.json";
import ordersTimeOut from "@/data/examples/orders-time-out.json";
import stockIsSlow from "@/data/examples/stock-is-slow.json";

import type { Report, Run } from "./types";

export interface Recording {
  run: Run;
  report: Report;
  markdown: string;
}

const RECORDINGS: ReadonlyMap<string, Recording> = new Map(
  Object.entries({
    "charges-fail": chargesFail as unknown as Recording,
    "orders-time-out": ordersTimeOut as unknown as Recording,
    "stock-is-slow": stockIsSlow as unknown as Recording,
  }),
);

export const examples = index;

export function recording(id: string | undefined): Recording | undefined {
  return id === undefined ? undefined : RECORDINGS.get(id);
}

/** What we really broke in a demo, shown once its investigation has ended. */
export function answerTo(preset: string | undefined): string | undefined {
  return preset === undefined ? undefined : new Map(Object.entries(answers)).get(preset);
}
