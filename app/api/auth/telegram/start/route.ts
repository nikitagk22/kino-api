import { createHash } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { consumeRateLimit, hashToken, requestMeta } from "@/lib/auth";
import { query } from "@/lib/db";
import {
  buildTelegramAuthorizationUrl,
  createOidcState,
  createPkcePair,
  getTelegramOidcConfig,
  isTelegramAuthEnabled,
  TELEGRAM_OIDC_STATE_COOKIE,
  TELEGRAM_OIDC_STATE_TTL_MINUTES,
  TelegramOidcError,
} from "@/lib/telegram-oidc";

export const dynamic = "force-dynamic";

function loginErrorResponse(request: NextRequest, code: string) {
  let origin = request.nextUrl.origin;
  const configured = process.env.PUBLIC_BASE_URL?.trim();
  if (configured) {
    try {
      origin = new URL(configured).origin;
    } catch {
      // Keep the request origin when PUBLIC_BASE_URL is invalid.
    }
  }
  const url = new URL("/auth/login", origin);
  url.searchParams.set("error", code);
  const response = NextResponse.redirect(url, 303);
  response.headers.set("Cache-Control", "no-store");
  return response;
}

export async function GET(request: NextRequest) {
  if (!isTelegramAuthEnabled()) return loginErrorResponse(request, "telegram_disabled");
  try {
    const config = getTelegramOidcConfig();
    const meta = await requestMeta();
    const bucket = meta.ip ?? createHash("sha256").update(meta.userAgent ?? "unknown").digest("hex");
    if (!(await consumeRateLimit(`telegram-oidc-start:${bucket}`, 30, 15))) {
      return loginErrorResponse(request, "telegram_rate_limited");
    }

    const state = createOidcState();
    const { verifier, challenge } = createPkcePair();
    await query(
      `INSERT INTO telegram_oidc_states (state_hash, code_verifier, redirect_uri, expires_at)
       VALUES ($1, $2, $3, NOW() + ($4 || ' minutes')::interval)`,
      [hashToken(state), verifier, config.redirectUri, TELEGRAM_OIDC_STATE_TTL_MINUTES],
    );

    const authorizationUrl = buildTelegramAuthorizationUrl({
      clientId: config.clientId,
      redirectUri: config.redirectUri,
      origin: config.origin,
      state,
      codeChallenge: challenge,
    });
    const response = NextResponse.redirect(authorizationUrl, 302);
    response.headers.set("Cache-Control", "no-store");
    response.cookies.set({
      name: TELEGRAM_OIDC_STATE_COOKIE,
      value: state,
      httpOnly: true,
      secure: process.env.COOKIE_SECURE === "true",
      sameSite: "lax",
      path: "/api/auth/telegram",
      maxAge: TELEGRAM_OIDC_STATE_TTL_MINUTES * 60,
    });
    return response;
  } catch (cause) {
    console.error("Telegram OIDC start failed:", cause instanceof Error ? cause.message : cause);
    return loginErrorResponse(
      request,
      cause instanceof TelegramOidcError && cause.code === "not_configured"
        ? "telegram_unavailable"
        : "telegram_failed",
    );
  }
}
