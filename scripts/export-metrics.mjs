import "./kino-config.mjs";
import { mkdir, rename, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import pg from "pg";

const connectionString = process.env.DATABASE_URL;

export async function exportMetrics(outputPath) {
  if (!connectionString) {
    throw new Error("DATABASE_URL is not set");
  }

  const client = new pg.Client({ connectionString, application_name: "kino-metrics-export" });
  await client.connect();

  try {
    // Ensure table exists even if run before migration
    await client.query(`
      CREATE TABLE IF NOT EXISTS api_metrics_hourly (
        bucket_hour TIMESTAMPTZ NOT NULL,
        key_prefix TEXT NOT NULL,
        endpoint_category TEXT NOT NULL,
        status_code INT NOT NULL,
        requests INT NOT NULL DEFAULT 1,
        total_duration_ms BIGINT NOT NULL DEFAULT 0,
        max_duration_ms INT NOT NULL DEFAULT 0,
        PRIMARY KEY (bucket_hour, key_prefix, endpoint_category, status_code)
      )
    `);

    // 1. Users and Keys
    const usersResult = await client.query(`
      SELECT 
        u.id AS user_id,
        u.username,
        u.telegram_username,
        u.telegram_id,
        k.key_prefix,
        k.created_at AS key_created_at,
        k.last_used_at,
        k.revoked_at
      FROM users u
      JOIN user_api_keys k ON u.id = k.user_id
      ORDER BY k.last_used_at DESC NULLS LAST, k.created_at DESC
    `);

    // 2. Metrics for last 24 hours grouped by key and endpoint
    const statsResult = await client.query(`
      SELECT 
        key_prefix,
        endpoint_category,
        status_code,
        SUM(requests)::int AS requests,
        SUM(total_duration_ms)::bigint AS total_duration_ms,
        MAX(max_duration_ms)::int AS max_duration_ms
      FROM api_metrics_hourly
      WHERE bucket_hour >= NOW() - INTERVAL '24 hours'
      GROUP BY key_prefix, endpoint_category, status_code
    `);

    // 3. Hourly trend for last 24 hours
    const hourlyResult = await client.query(`
      SELECT 
        bucket_hour,
        COUNT(DISTINCT key_prefix)::int AS active_keys,
        SUM(requests)::int AS requests,
        ROUND(SUM(total_duration_ms)::numeric / NULLIF(SUM(requests), 0), 1)::float AS avg_latency_ms,
        SUM(CASE WHEN status_code = 429 THEN requests ELSE 0 END)::int AS rate_limited_count,
        SUM(CASE WHEN status_code >= 500 THEN requests ELSE 0 END)::int AS server_errors_count
      FROM api_metrics_hourly
      WHERE bucket_hour >= NOW() - INTERVAL '24 hours'
      GROUP BY bucket_hour
      ORDER BY bucket_hour ASC
    `);

    // 4. DB activity snapshot
    const dbConnResult = await client.query(`
      SELECT count(*)::int AS total_connections
      FROM pg_stat_activity
      WHERE datname = current_database()
    `);

    // Aggregate stats per key
    const keyStats = new Map();
    let totalRequests24h = 0;
    let totalDuration24h = 0;
    const globalStatusCodes = {};

    for (const row of statsResult.rows) {
      totalRequests24h += row.requests;
      totalDuration24h += Number(row.total_duration_ms);
      globalStatusCodes[row.status_code] = (globalStatusCodes[row.status_code] || 0) + row.requests;

      let entry = keyStats.get(row.key_prefix);
      if (!entry) {
        entry = {
          requests: 0,
          totalDuration: 0,
          maxLatency: 0,
          rateLimitHits: 0,
          statusCodes: {},
          endpoints: {},
        };
        keyStats.set(row.key_prefix, entry);
      }

      entry.requests += row.requests;
      entry.totalDuration += Number(row.total_duration_ms);
      if (row.max_duration_ms > entry.maxLatency) {
        entry.maxLatency = row.max_duration_ms;
      }
      if (row.status_code === 429) {
        entry.rateLimitHits += row.requests;
      }
      entry.statusCodes[row.status_code] = (entry.statusCodes[row.status_code] || 0) + row.requests;
      entry.endpoints[row.endpoint_category] = (entry.endpoints[row.endpoint_category] || 0) + row.requests;
    }

    const registeredUsersCount = new Set(usersResult.rows.map((r) => r.user_id)).size;
    const activeKeysCount = usersResult.rows.filter((r) => !r.revoked_at).length;

    // Build per-user detail list
    const usersDynamics = [];
    const seenUsers = new Set();

    for (const user of usersResult.rows) {
      if (user.revoked_at && !keyStats.has(user.key_prefix)) continue;
      const stats = keyStats.get(user.key_prefix);

      const endpointsList = stats
        ? Object.entries(stats.endpoints)
            .map(([endpoint, count]) => ({ endpoint, requests: count }))
            .sort((a, b) => b.requests - a.requests)
        : [];

      usersDynamics.push({
        user_id: user.user_id,
        username: user.username,
        telegram_username: user.telegram_username ?? null,
        key_prefix: user.key_prefix,
        is_revoked: Boolean(user.revoked_at),
        last_used_at: user.last_used_at ? new Date(user.last_used_at).toISOString() : null,
        requests_24h: stats?.requests ?? 0,
        avg_latency_ms: stats && stats.requests > 0 ? Math.round((stats.totalDuration / stats.requests) * 10) / 10 : null,
        max_latency_ms: stats?.maxLatency ?? 0,
        rate_limit_hits_429: stats?.rateLimitHits ?? 0,
        status_codes: stats?.statusCodes ?? {},
        top_endpoints: endpointsList.slice(0, 10),
      });

      if (user.last_used_at) {
        const lastSeenMs = new Date(user.last_used_at).getTime();
        if (Date.now() - lastSeenMs <= 24 * 3600 * 1000) {
          seenUsers.add(user.user_id);
        }
      }
    }

    const appReplicas = Number(process.env.APP_REPLICAS);
    const dbPoolPerReplica = Number(process.env.DB_POOL_MAX);
    const rateLimitPerSecond = Number(process.env.API_RATE_LIMIT_PER_SECOND);

    const report = {
      generated_at: new Date().toISOString(),
      summary_24h: {
        total_registered_users: registeredUsersCount,
        total_active_keys: activeKeysCount,
        active_users_last_24h: seenUsers.size,
        total_requests: totalRequests24h,
        avg_latency_ms: totalRequests24h > 0 ? Math.round((totalDuration24h / totalRequests24h) * 10) / 10 : 0,
        rate_limit_hits_429: globalStatusCodes[429] ?? 0,
        server_errors_5xx: Object.entries(globalStatusCodes)
          .filter(([code]) => Number(code) >= 500)
          .reduce((sum, [, count]) => sum + count, 0),
        status_distribution: globalStatusCodes,
      },
      infrastructure: {
        target_rate_limit_per_key_rps: rateLimitPerSecond,
        app_replicas: appReplicas,
        db_pool_per_replica: dbPoolPerReplica,
        db_pool_total_capacity: dbPoolPerReplica * appReplicas,
        current_postgres_connections: dbConnResult.rows[0]?.total_connections ?? 0,
        max_postgres_connections: 100,
      },
      users: usersDynamics,
      hourly_trend: hourlyResult.rows.map((row) => ({
        hour: new Date(row.bucket_hour).toISOString(),
        active_keys: row.active_keys,
        requests: row.requests,
        avg_latency_ms: row.avg_latency_ms ?? 0,
        rate_limited_count: row.rate_limited_count,
        server_errors_count: row.server_errors_count,
      })),
    };

    const target = outputPath || resolve(process.cwd(), "data/metrics.json");
    await mkdir(dirname(target), { recursive: true });
    const tempTarget = `${target}.tmp-${process.pid}`;
    await writeFile(tempTarget, JSON.stringify(report, null, 2), "utf8");
    await rename(tempTarget, target);

    return report;
  } finally {
    await client.end();
  }
}

// CLI Execution
if (process.argv[1] && process.argv[1].endsWith("export-metrics.mjs")) {
  const customTarget = process.argv[2] ? resolve(process.cwd(), process.argv[2]) : undefined;
  exportMetrics(customTarget)
    .then((report) => {
      console.log(`\n=== KINO API METRICS SUMMARY (${report.generated_at}) ===`);
      console.log(`Registered users:    ${report.summary_24h.total_registered_users} (Active keys: ${report.summary_24h.total_active_keys})`);
      console.log(`Active in last 24h:  ${report.summary_24h.active_users_last_24h} users`);
      console.log(`Total requests 24h:  ${report.summary_24h.total_requests}`);
      console.log(`Average latency:     ${report.summary_24h.avg_latency_ms} ms`);
      console.log(`Rate limit hits:     ${report.summary_24h.rate_limit_hits_429}`);
      console.log(`Status distribution: ${JSON.stringify(report.summary_24h.status_distribution)}`);
      console.log(`Replicas:            ${report.infrastructure.app_replicas}`);
      console.log(`DB Pool Total:       ${report.infrastructure.db_pool_total_capacity} (Current connections: ${report.infrastructure.current_postgres_connections})`);
      console.log(`\nWritten to: ${customTarget || resolve(process.cwd(), "data/metrics.json")}`);
    })
    .catch((err) => {
      console.error("[metrics] Error exporting metrics:", err);
      process.exit(1);
    });
}
