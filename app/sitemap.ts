import type { MetadataRoute } from "next";
export const dynamic = "force-dynamic";
export default function sitemap(): MetadataRoute.Sitemap { const base = process.env.PUBLIC_BASE_URL!; return ["", "/docs", "/status", "/privacy", "/terms"].map((path, index) => ({ url: `${base}${path}`, lastModified: new Date(), changeFrequency: index === 0 ? "daily" : "weekly", priority: index === 0 ? 1 : .7 })); }
