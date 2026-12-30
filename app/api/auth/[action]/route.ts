import { NextRequest, NextResponse } from "next/server";
import {
  SESSION_COOKIE, activeApiKeys, getCurrentUser,
  issueApiKey, revokeCurrentSession,
  isAdminUser, issueAdminApiKey, allAdminApiKeys, updateApiKey, revokeApiKey, deleteApiKey,
} from "@/lib/auth";
import { invalidateKeyRateLimitCache } from "@/lib/rate-limit";
import { isAllowedMutationOrigin } from "@/lib/request-security";

export const dynamic = "force-dynamic";

function result(data: unknown, status = 200) {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

function failure(message: string, status = 400, code = "INVALID_REQUEST") {
  return result({ error: { code, message } }, status);
}

async function body(request: NextRequest) {
  try { return await request.json() as Record<string, unknown>; } catch { return {}; }
}

async function logout() {
  await revokeCurrentSession();
  const response = result({ data: { authenticated: false } });
  response.cookies.set({ name: SESSION_COOKIE, value: "", path: "/", maxAge: 0 });
  return response;
}

export async function GET(request: NextRequest, context: { params: Promise<{ action: string }> }) {
  try {
    const { action } = await context.params;
    if (action === "me") {
      const user = await getCurrentUser();
      return user ? result({ data: { user, apiKeys: await activeApiKeys(user.id) } }) : failure("Необходимо войти в аккаунт.", 401, "UNAUTHORIZED");
    }
    if (action === "admin-keys") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      return result({ data: { keys: await allAdminApiKeys() } });
    }
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}

export async function POST(request: NextRequest, context: { params: Promise<{ action: string }> }) {
  const { action } = await context.params;
  if (!isAllowedMutationOrigin(request)) return failure("Cross-site запрос отклонён.", 403, "FORBIDDEN");
  try {
    if (action === "logout") return logout();
    if (action === "api-key") {
      const user = await getCurrentUser();
      if (!user) return failure("Необходимо войти в аккаунт.", 401, "UNAUTHORIZED");
      const data = await body(request);
      const token = await issueApiKey(user.id, String(data.name ?? "Default"));
      return result({ data: { token, shownOnce: true } }, 201);
    }
    if (action === "admin-key-create") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const name = String(data.name ?? "Дополнительный").trim().slice(0, 60);
      const rawRps = data.rateLimit === null || data.rateLimit === undefined || data.rateLimit === "" ? 8 : Number(data.rateLimit);
      if (!Number.isFinite(rawRps) || rawRps < 1 || rawRps > 30) {
        return failure("Лимит запросов должен быть от 1 до 30 в секунду.", 400, "INVALID_RATE_LIMIT");
      }
      const targetUserId = typeof data.userId === "number" && Number.isSafeInteger(data.userId) && data.userId > 0 ? data.userId : user.id;
      const created = await issueAdminApiKey({ userId: targetUserId, name, rateLimit: Math.round(rawRps) });
      invalidateKeyRateLimitCache();
      return result({ data: created }, 201);
    }
    if (action === "admin-key-update") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      if (typeof data.name !== "string") return failure("Не указано название ключа.");
      const rawRps = data.rateLimit === null || data.rateLimit === undefined || data.rateLimit === "" ? 8 : Number(data.rateLimit);
      if (!Number.isFinite(rawRps) || rawRps < 1 || rawRps > 30) {
        return failure("Лимит запросов должен быть от 1 до 30 в секунду.", 400, "INVALID_RATE_LIMIT");
      }
      await updateApiKey(keyId, data.name, Math.round(rawRps));
      invalidateKeyRateLimitCache();
      return result({ data: { updated: true } });
    }
    if (action === "admin-key-revoke") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      await revokeApiKey(keyId);
      invalidateKeyRateLimitCache();
      return result({ data: { revoked: true } });
    }
    if (action === "admin-key-delete") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      await deleteApiKey(keyId);
      invalidateKeyRateLimitCache();
      return result({ data: { deleted: true } });
    }
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}
