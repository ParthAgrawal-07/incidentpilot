import qrcode from "qrcode-generator";

/** The empty edge around the squares that readers need. */
const QUIET = 4;

/** A QR code made in the browser, so what is in it goes to nobody. */
export function QrCode({ text, label }: { text: string; label: string }) {
  const code = qrcode(0, "M"); // 0: the smallest that fits
  code.addData(text);
  code.make();
  const size = code.getModuleCount();
  let squares = "";
  for (let row = 0; row < size; row += 1) {
    for (let column = 0; column < size; column += 1) {
      if (code.isDark(row, column)) squares += `M${column + QUIET} ${row + QUIET}h1v1h-1z`;
    }
  }
  const edge = size + 2 * QUIET;
  return (
    <svg viewBox={`0 0 ${edge} ${edge}`} role="img" aria-label={label} shapeRendering="crispEdges">
      <path d={squares} />
    </svg>
  );
}
