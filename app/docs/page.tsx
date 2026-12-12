import type { Metadata } from "next";
import { DocsPortal } from "@/components/DocsPortal";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Документация API — Kino API", description: "Endpoint-ы Kino API, параметры запросов, примеры JSON-ответов и OpenAPI 3.1.", alternates: { canonical: "/docs" } };
export default function DocsPage() {
  const baseUrl = process.env.PUBLIC_BASE_URL!.replace(/\/+$/, "");
  return <DocsPortal baseUrl={baseUrl} />;
}
