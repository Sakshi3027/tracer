import "./globals.css";
import Link from "next/link";

export const metadata = { title: "tracer", description: "Finds the root cause of an outage" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="border-b border-line">
          <div className="mx-auto max-w-6xl px-6 py-4 flex items-baseline gap-6">
            <Link href="/" className="font-mono text-lg text-white">tracer</Link>
            <span className="text-sm text-dim">finds the root cause of an outage, and gets graded on it</span>
          </div>
        </header>
        <main className="mx-auto max-w-6xl px-6 py-8">{children}</main>
      </body>
    </html>
  );
}
