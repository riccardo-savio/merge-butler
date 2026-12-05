import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";

import { AppSidebar } from "@/components/app-sidebar";

import "./globals.css";

const sans = Inter({ subsets: ["latin"], variable: "--font-sans" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono" });

export const metadata: Metadata = {
  title: "MaRa",
  description: "Agente locale per CI fallite e review sulle mie Merge Request GitLab",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="it" className={`${sans.variable} ${mono.variable}`}>
      <body className="min-h-screen font-sans text-sm antialiased">
        <div className="flex min-h-screen flex-wrap">
          <AppSidebar />
          <main className="min-w-0 flex-[999_1_560px] px-5 py-6 md:px-8 md:pb-10 md:pt-7">{children}</main>
        </div>
      </body>
    </html>
  );
}
