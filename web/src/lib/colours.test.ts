import { readFileSync } from "node:fs";

import { expect, it } from "vitest";

import { CANVAS } from "./theme";

const css = readFileSync("src/app/globals.css", "utf8"); // npm test runs in web/

/** The colours set in the block of globals.css that starts with ``selector``. */
function colours(selector: string): Record<string, string> {
  const start = css.indexOf(`${selector} {`);
  const block = css.slice(start, css.indexOf("\n}", start));
  return Object.fromEntries([...block.matchAll(/--([a-z-]+): (#[0-9a-f]{6})/g)].map((m) => [m[1] ?? "", m[2] ?? ""]));
}

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((at) => {
    const part = parseInt(hex.slice(at, at + 2), 16) / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [dark, light] = [luminance(a), luminance(b)].sort((x, y) => x - y) as [number, number];
  return (light + 0.05) / (dark + 0.05);
}

const dark = colours(":root");
const light = { ...dark, ...colours(':root[data-theme="light"]') };

it.each([
  ["dark", dark],
  ["light", light],
])("keeps text readable in the %s theme (WCAG AA)", (name, theme) => {
  const colour = (key: string) => theme[key] ?? expect.fail(`no --${key}`);
  for (const words of ["ink", "soft", "mark-ink", "bad", "ok", "wait", "run"]) {
    for (const back of ["canvas", "surface", "raised"]) {
      expect(contrast(colour(words), colour(back)), `${words} on ${back}`).toBeGreaterThanOrEqual(4.5);
    }
  }
  for (const [words, back] of [["on-mark", "mark"], ["on-broken", "broken"], ["canvas", "press"]] as const) {
    expect(contrast(colour(words), colour(back)), `${words} on ${back}`).toBeGreaterThanOrEqual(4.5);
  }
  // The edges of fields and buttons.
  expect(contrast(colour("edge"), colour("canvas"))).toBeGreaterThanOrEqual(3);
  expect(theme.canvas).toBe(CANVAS[name as "dark" | "light"]);
});
