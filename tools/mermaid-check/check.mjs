// Usage: node check.mjs <markdown files...>; exits 1 if any ```mermaid block fails to parse.
import { JSDOM } from 'jsdom';
import fs from 'fs';
const dom = new JSDOM('<!doctype html><html><body></body></html>');
globalThis.window = dom.window; globalThis.document = dom.window.document;
const { default: mermaid } = await import('mermaid');
mermaid.initialize({ startOnLoad: false });
let bad = 0;
for (const f of process.argv.slice(2)) {
  const txt = fs.readFileSync(f, 'utf8');
  const blocks = [...txt.matchAll(/```mermaid\n([\s\S]*?)```/g)].map(m => m[1]);
  for (const [i, b] of blocks.entries()) {
    try { await mermaid.parse(b); console.log('ok  ', f, i); }
    catch (e) { bad++; console.log('FAIL', f, i, String(e.message || e).slice(0, 300)); }
  }
}
process.exit(bad ? 1 : 0);
