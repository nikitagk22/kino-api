import type { Metadata } from "next";
import { AuthShell } from "@/components/AuthShell";

export const metadata: Metadata = { title: { default: "Аккаунт", template: "%s — Kino API" }, robots: { index: false, follow: false } };
export default function Layout({ children }: { children: React.ReactNode }) { return <AuthShell>{children}</AuthShell>; }
