import type { MetadataRoute } from "next";
export default function robots(): MetadataRoute.Robots { const base = process.env.PUBLIC_BASE_URL!; return { rules: [{ userAgent: "*", allow: ["/", "/docs", "/status", "/privacy", "/terms"], disallow: ["/account", "/admin", "/auth", "/api"] }], sitemap: `${base}/sitemap.xml` }; }
