import { NextRequest, NextResponse } from "next/server";
import { getCurrentUser, isAdminUser } from "@/lib/auth";
import { isMasterApiKey } from "@/lib/http";
import { isAllowedMutationOrigin } from "@/lib/request-security";
import {
  banIp,
  listIpStats,
  parseBanMinutes,
  parseIpStatsSort,
  unbanIp,
} from "@/lib/ip-admin";
import { ipAutoBanAfter, ipAutoBanMinutes, ipAutoBanWindowMinutes, ipRateLimitBurst, ipRateLimitPerSecond } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

function json(data: unknown, status = 200) {
  return NextResponse.json(data, {
    status,
    headers: { "Cache-Control": "private, no-store" },
  });
}

function failure(message: string, status = 400, code = "INVALID_REQUEST") {
  return json({ error: { code, message } }, status);
}

type AdminAuth = { actor: string; session: boolean } | { error: 401 | 403 };

async function authorizeAdmin(request: NextRequest): Promise<AdminAuth> {
  if (isMasterApiKey(request)) return { actor: "master-key", session: false };
  const user = await getCurrentUser();
  if (!user) return { error: 401 };
  if (!isAdminUser(user)) return { error: 403 };
  return { actor: `user:${user.id}`, session: true };
}

export async function GET(request: NextRequest) {
  try {
    const auth = await authorizeAdmin(request);
    if ("error" in auth) {
      return failure(
        auth.error === 401 ? "Необходимо войти в аккаунт." : "Доступ запрещён.",
        auth.error,
        auth.error === 401 ? "UNAUTHORIZED" : "FORBIDDEN",
      );
    }

    const params = request.nextUrl.searchParams;
    const limit = Number(params.get("limit") ?? 50);
    const offset = Number(params.get("offset") ?? 0);
    const result = await listIpStats({
      q: params.get("q") ?? "",
      sort: parseIpStatsSort(params.get("sort")),
      limit: Number.isFinite(limit) ? limit : 50,
      offset: Number.isFinite(offset) ? offset : 0,
      bannedOnly: params.get("banned") === "1",
    });

    return json({
      data: {
        ...result,
        rateLimit: ipRateLimitPerSecond(),
        burst: ipRateLimitBurst(),
        autoBanAfter: ipAutoBanAfter(),
        autoBanWindowMinutes: ipAutoBanWindowMinutes(),
        autoBanMinutes: ipAutoBanMinutes(),
      },
    });
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось загрузить статистику по IP.", 500, "INTERNAL_ERROR");
  }
}

export async function POST(request: NextRequest) {
  try {
    const auth = await authorizeAdmin(request);
    if ("error" in auth) {
      return failure(
        auth.error === 401 ? "Необходимо войти в аккаунт." : "Доступ запрещён.",
        auth.error,
        auth.error === 401 ? "UNAUTHORIZED" : "FORBIDDEN",
      );
    }
    if (auth.session && !isAllowedMutationOrigin(request)) {
      return failure("Cross-site запрос отклонён.", 403, "FORBIDDEN");
    }

    const body = await request.json().catch(() => null) as Record<string, unknown> | null;
    if (!body) return failure("Тело запроса должно быть JSON.");

    if (body.action === "ban") {
      const minutes = parseBanMinutes(body.minutes);
      if (!minutes) return failure("Срок бана должен быть от 1 до 43200 минут.");
      try {
        const item = await banIp({
          ip: String(body.ip ?? ""),
          minutes,
          reason: typeof body.reason === "string" ? body.reason : null,
          actor: auth.actor,
        });
        return json({ data: { item } });
      } catch (cause) {
        if (cause instanceof Error && cause.message === "INVALID_IP") {
          return failure("Некорректный IP-адрес.");
        }
        throw cause;
      }
    }

    if (body.action === "unban") {
      try {
        const item = await unbanIp(String(body.ip ?? ""));
        if (!item) return failure("IP не найден.", 404, "NOT_FOUND");
        return json({ data: { item } });
      } catch (cause) {
        if (cause instanceof Error && cause.message === "INVALID_IP") {
          return failure("Некорректный IP-адрес.");
        }
        throw cause;
      }
    }

    return failure("Неизвестное действие.");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить действие.", 500, "INTERNAL_ERROR");
  }
}
