import type { Metadata } from "next";
// Radix par morceaux : la feuille complète (toutes les palettes, la mise en page) pesait 705 Ko.
// Couleurs : orange (accent), sand (gris du thème) et celles des badges et boutons (components/ui).
import "@radix-ui/themes/tokens/base.css";
import "@radix-ui/themes/tokens/colors/amber.css";
import "@radix-ui/themes/tokens/colors/gray.css";
import "@radix-ui/themes/tokens/colors/green.css";
import "@radix-ui/themes/tokens/colors/orange.css";
import "@radix-ui/themes/tokens/colors/red.css";
import "@radix-ui/themes/tokens/colors/sand.css";
import "@radix-ui/themes/components.css";
import "@radix-ui/themes/utilities.css";
import "./globals.css";
import { AppThemeProvider } from "@/components/theme-provider";

export const metadata: Metadata = {
  title: "SDK Local Manager",
  description: "Sudokeys - vos projets Odoo locaux, réunis dans un seul espace.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="fr" suppressHydrationWarning>
      <body>
        <AppThemeProvider>{children}</AppThemeProvider>
      </body>
    </html>
  );
}
