import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import { connection } from "next/server";
import type { ReactNode } from "react";

import "./globals.css";

const figtree = localFont({
  src: "./figtree.woff2",
  weight: "300 900",
  display: "swap",
  variable: "--font-figtree",
});

const description =
  "IncidentPilot investigates production alerts. It reads your metrics, logs and code, names the likely cause and links every claim to its evidence.";

export const metadata: Metadata = {
  metadataBase: new URL("https://incidentpilot-lac.vercel.app"),
  title: { default: "IncidentPilot: find out why production broke", template: "%s, IncidentPilot" },
  description,
  openGraph: {
    type: "website",
    title: "IncidentPilot: find out why production broke",
    description:
      "Break our demo shop and watch IncidentPilot look for the cause, with evidence for every claim.",
    images: [{ url: "/shots/report.webp", width: 1600, height: 1127 }],
  },
};

export const viewport: Viewport = { colorScheme: "dark", themeColor: "#0b0c0d" };

export default async function RootLayout({ children }: { children: ReactNode }) {
  await connection(); // every page is made per request, so it can carry the nonce of src/proxy.ts
  return (
    <html lang="en" className={figtree.variable}>
      <body>{children}</body>
    </html>
  );
}
