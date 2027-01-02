import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import { cookies } from "next/headers";
import { connection } from "next/server";
import type { ReactNode } from "react";

import { Toasts } from "@/components/common/Toasts";
import { siteAddress } from "@/lib/operator";
import { CANVAS, THEME_COOKIE, themeNamed, type Theme } from "@/lib/theme";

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
  metadataBase: siteAddress(),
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

const pickedTheme = async (): Promise<Theme> => themeNamed((await cookies()).get(THEME_COOKIE)?.value);

export async function generateViewport(): Promise<Viewport> {
  const theme = await pickedTheme();
  return { colorScheme: theme, themeColor: CANVAS[theme] };
}

export default async function RootLayout({ children }: { children: ReactNode }) {
  await connection(); // every page is made per request, so it can carry the nonce of src/proxy.ts
  return (
    <html lang="en" className={figtree.variable} data-theme={await pickedTheme()}>
      <body>
        {children}
        <Toasts />
      </body>
    </html>
  );
}
