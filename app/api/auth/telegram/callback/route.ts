import { createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import {
  consumeRateLimit,
  createTelegramSession,
  hashToken,
  requestMeta,
  sessionCookie,
} from "@/lib/auth";
import { query } from "@/lib/db";
import {
  exchangeTelegramCode,
  getTelegramOidcConfig,
  isTelegramAuthEnabled,
  TELEGRAM_OIDC_STATE_COOKIE,
  TelegramOidcError,
  verifyTelegramIdToken,
} from "@/lib/telegram-oidc";

export const dynamic = "force-dynamic";

function appOrigin(request: NextRequest) {
  const configured = process.env.PUBLIC_BASE_URL?.trim();
  if (configured) {
    try {
      return new URL(configured).origin;
    } catch {
      // Fall back to the request origin.
    }
  }
  return request.nextUrl.origin;
}

function clearStateCookie(response: NextResponse) {
  response.cookies.set({
    name: TELEGRAM_OIDC_STATE_COOKIE,
    value: "",
    httpOnly: true,
    secure: process.env.COOKIE_SECURE === "true",
    sameSite: "lax",
    path: "/api/auth/telegram",
    maxAge: 0,
  });
}

function loginErrorResponse(request: NextRequest, code: string) {
  const url = new URL("/auth/login", appOrigin(request));
  url.searchParams.set("error", code);
  const response = NextResponse.redirect(url, 303);
  response.headers.set("Cache-Control", "no-store");
  clearStateCookie(response);
  return response;
}

function sameValue(left: string, right: string) {
  const a = Buffer.from(left);
  const b = Buffer.from(right);
  return a.length === b.length && timingSafeEqual(a, b);
}

export async function GET(request: NextRequest) {
  if (!isTelegramAuthEnabled()) return loginErrorResponse(request, "telegram_disabled");
  try {
    const params = request.nextUrl.searchParams;
    const providerError = params.get("error");
    if (providerError) {
      return loginErrorResponse(
        request,
        providerError === "access_denied" ? "telegram_denied" : "telegram_failed",
      );
    }

    const state = params.get("state") ?? "";
    const code = params.get("code") ?? "";
    if (!/^[A-Za-z0-9_-]{20,128}$/.test(state) || !code || code.length > 4096) {
      return loginErrorResponse(request, "telegram_failed");
    }
    const stateCookie = request.cookies.get(TELEGRAM_OIDC_STATE_COOKIE)?.value ?? "";
    if (!stateCookie || !sameValue(stateCookie, state)) {
      return loginErrorResponse(request, "telegram_state");
    }

    const meta = await requestMeta();
    const bucket = meta.ip ?? createHash("sha256").update(meta.userAgent ?? "unknown").digest("hex");
    if (!(await consumeRateLimit(`telegram-oidc-callback:${bucket}`, 60, 15))) {
      return loginErrorResponse(request, "telegram_rate_limited");
    }

    const stored = await query<{ code_verifier: string; redirect_uri: string }>(
      `UPDATE telegram_oidc_states
          SET used_at = NOW()
        WHERE state_hash = $1 AND used_at IS NULL AND expires_at > NOW()
        RETURNING code_verifier, redirect_uri`,
      [hashToken(state)],
    );
    const loginRequest = stored.rows[0];
    if (!loginRequest) return loginErrorResponse(request, "telegram_expired");

    const config = getTelegramOidcConfig();
    const idToken = await exchangeTelegramCode({
      code,
      codeVerifier: loginRequest.code_verifier,
      redirectUri: loginRequest.redirect_uri,
      clientId: config.clientId,
      clientSecret: config.clientSecret,
    });
    const { profile } = await verifyTelegramIdToken(idToken, { clientId: config.clientId });
    const { sessionToken } = await createTelegramSession(profile, meta);

    const response = NextResponse.redirect(new URL("/account", appOrigin(request)), 303);
    response.headers.set("Cache-Control", "no-store");
    response.cookies.set(sessionCookie(sessionToken));
    clearStateCookie(response);
    return response;
  } catch (cause) {
    console.error("Telegram OIDC callback failed:", cause instanceof Error ? cause.message : cause);
    return loginErrorResponse(
      request,
      cause instanceof TelegramOidcError && cause.code === "not_configured"
        ? "telegram_unavailable"
        : "telegram_failed",
    );
  }
}
