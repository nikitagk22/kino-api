import { NextResponse, type NextRequest } from "next/server";

const STATUS_CHECK_TIMEOUT_MS = 4000;
const HEALTH_URL = process.env.HEALTHCHECK_INTERNAL_URL?.trim() || "http://127.0.0.1:3000/health";

function unavailablePage() {
  return `<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Статус API — Kino API</title>
<style>
body{margin:0;background:#0b0d10;color:#f5f7fa;font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;display:grid;min-height:100vh;place-items:center}
main{max-width:34rem;padding:2rem;text-align:center}
span{color:#f59e0b;font-size:.75rem;letter-spacing:.12em}
h1{margin:.75rem 0;font-size:2rem}
p{color:#aab2bd}
a{color:#f5f7fa}
</style>
</head>
<body><main><span>СТАТУС СИСТЕМЫ</span><h1>Наблюдаем неполадки</h1><p>API временно недоступен. Попробуйте открыть страницу чуть позже.</p><p><a href="/">На главную</a></p></main></body>
</html>`;
}

async function isHealthy(): Promise<boolean> {
  try {
    const response = await fetch(HEALTH_URL, {
      cache: "no-store",
      signal: AbortSignal.timeout(STATUS_CHECK_TIMEOUT_MS),
    });
    return response.ok;
  } catch {
    return false;
  }
}

export async function proxy(request: NextRequest) {
  if (request.nextUrl.pathname !== "/status") return NextResponse.next();
  if (await isHealthy()) return NextResponse.next();
  return new NextResponse(unavailablePage(), {
    status: 503,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Retry-After": "30",
    },
  });
}

export const config = {
  matcher: "/status",
};
