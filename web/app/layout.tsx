import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";
import FreshnessBadge from "@/components/FreshnessBadge";
import Citations from "@/components/Citations";

export const metadata: Metadata = {
  title: "Prix immobiliers France · DVF",
  description:
    "Prix médians des ventes notariées (DVF) par commune, quartier et région. Projet d'étude, agrégats uniquement.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="fr">
      {/* extensions (Grammarly) stamp attributes on <body> before React hydrates */}
      <body suppressHydrationWarning>
        <header className="topbar">
          <div className="brand">
            <Link href="/">Prix immobiliers · France</Link>
            <span className="tag">ventes notariées DVF · ancien</span>
          </div>
          <nav>
            <FreshnessBadge />
            <Link href="/methodologie/">Méthodologie</Link>
          </nav>
        </header>
        <main>{children}</main>
        <Citations />
      </body>
    </html>
  );
}
