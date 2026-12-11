import type { Metadata, Viewport } from "next";
import "./globals.css";
import "./overrides.css";

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export const metadata: Metadata = {
  metadataBase: new URL(process.env.PUBLIC_BASE_URL!),
  title: { default: "Kino API — API фильмов и сериалов", template: "%s | Kino API" },
  description: "API каталога фильмов, сериалов, персон, сезонов, эпизодов и таймингов.",
  keywords: ["API фильмов", "API сериалов", "кино API", "TMDB API", "Kinopoisk API", "база фильмов"],
  applicationName: "Kino API",
  authors: [{ name: "Kino API" }],
  robots: { index: true, follow: true },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="ru">
      <body>{children}</body>
    </html>
  );
}
