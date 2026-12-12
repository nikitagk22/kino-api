import { NextRequest } from "next/server";
import { query } from "@/lib/db";
import { error, isMasterApiKey, json } from "@/lib/http";
import { skipdbCounts } from "@/lib/skipdb";
import { providerUsageHealth, readProviderUsage } from "@/lib/provider-quota";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  if (!isMasterApiKey(request)) {
    return error(403, "FORBIDDEN", "Master API key required");
  }
  try {
    const [providers, skipdb, pending, aniskip] = await Promise.all([
      readProviderUsage(),
      skipdbCounts(),
      query<{ count: string }>(
        "SELECT count(*)::text AS count FROM skipdb_sync_state WHERE status='pending'",
      ),
      query<{ count: string }>("SELECT count(*)::text AS count FROM aniskip_segments"),
    ]);

    const skipdbApi = providers.find((row) => row.provider === "skipdb_api");
    const skipdbUsage = providers.find((row) => row.provider === "skipdb");
    return json({
      data: {
        status: providerUsageHealth(providers),
        providers,
        skipdb: {
          apiRequests: skipdbApi?.requests ?? 0,
          apiRemaining: skipdbApi?.remaining ?? null,
          dumpRows: skipdb.dumpRows,
          apiRows: skipdb.apiRows,
          exactHits: skipdbUsage?.exactHits ?? 0,
          pendingRows: Number(pending.rows[0]?.count ?? 0),
        },
        aniskip: {
          dumpRows: Number(aniskip.rows[0]?.count ?? 0),
        },
      },
    });
  } catch {
    return error(503, "DATABASE_UNAVAILABLE", "Provider usage is unavailable");
  }
}
