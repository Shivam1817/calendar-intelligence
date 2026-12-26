import "./globals.css";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Calendar Intelligence — economic calendar, hybrid RAG & MCP tools",
  description:
    "Multi-source economic calendar (FRED, BLS, ECB, WorldBank) with dedup ingestion, cited hybrid RAG, allowlisted MCP tools and a prompt-injection red-team harness.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
