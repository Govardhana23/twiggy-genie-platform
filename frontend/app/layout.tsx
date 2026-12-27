import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";

import { CartDrawer } from "@/components/CartDrawer";
import { Providers } from "@/components/Providers";
import { SiteHeader } from "@/components/SiteHeader";
import "./globals.css";
import "./styles/landing.css";
import "./styles/auth.css";
import "./styles/chat.css";
import "./styles/account.css";
import "./styles/pages.css";

export const metadata: Metadata = {
  title: {
    default: "Twiggy Genie — Food, granted wisely",
    template: "%s · Twiggy Genie",
  },
  description:
    "Twiggy Genie is a real food-ordering agent with backend-enforced dietary safety, allergen checks, database prices, explicit confirmations and a Streamable HTTP MCP server.",
  applicationName: "Twiggy Genie",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#0d0b0a",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Providers>
          <SiteHeader />
          <CartDrawer />
          <main className="app-main">{children}</main>
        </Providers>
      </body>
    </html>
  );
}
