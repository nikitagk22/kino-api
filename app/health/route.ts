import { NextResponse } from "next/server";
import { query } from "../../lib/db";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const DATABASE_TIMEOUT_MS = 3000;

async function checkDatabase(): Promise<number> {
  const started = performance.now();
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    await Promise.race([
      query("SELECT 1"),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error("database health check timed out")), DATABASE_TIMEOUT_MS);
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
  return Math.max(1, Math.round(performance.now() - started));
}

export async function GET() {
  try {
    const latencyMs = await checkDatabase();
    return NextResponse.json(
      { status: "ok", database: "ok", latencyMs },
      { status: 200, headers: { "Cache-Control": "no-store" } },
    );
  } catch {
    return NextResponse.json(
      { status: "unavailable", database: "error" },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }
}
