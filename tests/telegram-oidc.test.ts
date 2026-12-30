import { createHash, generateKeyPairSync, sign, type JsonWebKey } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TELEGRAM_OIDC_AUTHORIZATION_ENDPOINT,
  TELEGRAM_OIDC_STATE_TTL_MINUTES,
  TelegramOidcError,
  buildTelegramAuthorizationUrl,
  createOidcState,
  createPkcePair,
  exchangeTelegramCode,
  getTelegramOidcConfig,
  isTelegramAuthEnabled,
  resetTelegramJwksCacheForTests,
  verifyTelegramIdToken,
} from "../lib/telegram-oidc";

const NOW_MS = 1_700_000_000_000;
const NOW_SECONDS = Math.floor(NOW_MS / 1000);
const CLIENT_ID = "123456789";

function rsaKey(kid = "rsa-1") {
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = { ...(publicKey.export({ format: "jwk" }) as JsonWebKey), kid, alg: "RS256", use: "sig" };
  return { privateKey, jwk };
}

function ecKey(kid = "ec-1") {
  const { privateKey, publicKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
  const jwk = { ...(publicKey.export({ format: "jwk" }) as JsonWebKey), kid, alg: "ES256", use: "sig" };
  return { privateKey, jwk };
}

function edKey(kid = "ed-1") {
  const { privateKey, publicKey } = generateKeyPairSync("ed25519");
  const jwk = { ...(publicKey.export({ format: "jwk" }) as JsonWebKey), kid, alg: "EdDSA", use: "sig" };
  return { privateKey, jwk };
}

function signJwt(
  claims: Record<string, unknown>,
  privateKey: ReturnType<typeof generateKeyPairSync>["privateKey"],
  header: Record<string, unknown>,
): string {
  const encodedHeader = Buffer.from(JSON.stringify(header)).toString("base64url");
  const encodedPayload = Buffer.from(JSON.stringify(claims)).toString("base64url");
  const input = `${encodedHeader}.${encodedPayload}`;
  let signature: Buffer;
  if (header.alg === "RS256") signature = sign("sha256", Buffer.from(input), privateKey);
  else if (header.alg === "ES256" || header.alg === "ES256K") {
    signature = sign("sha256", Buffer.from(input), { key: privateKey, dsaEncoding: "ieee-p1363" });
  } else if (header.alg === "EdDSA") signature = sign(null, Buffer.from(input), privateKey);
  else throw new Error(`unsupported test algorithm ${String(header.alg)}`);
  return `${input}.${signature.toString("base64url")}`;
}

function claims(overrides: Record<string, unknown> = {}) {
  return {
    iss: "https://oauth.telegram.org",
    aud: CLIENT_ID,
    sub: "1234123412341234123",
    iat: NOW_SECONDS - 10,
    exp: NOW_SECONDS + 3600,
    id: 987654321,
    name: "John Doe",
    given_name: "John",
    family_name: "Doe",
    preferred_username: "johndoe",
    picture: "https://cdn4.telesco.pe/file/example.jpg",
    ...overrides,
  };
}

async function expectOidcError(promise: Promise<unknown>, code: TelegramOidcError["code"]) {
  await expect(promise).rejects.toMatchObject({ name: "TelegramOidcError", code });
}

afterEach(() => {
  resetTelegramJwksCacheForTests();
  vi.restoreAllMocks();
});

describe("Telegram OIDC configuration and request", () => {
  it("builds the authorization URL with OIDC, PKCE and state parameters", () => {
    const { verifier, challenge } = createPkcePair();
    expect(verifier).toMatch(/^[A-Za-z0-9_-]{64}$/);
    expect(challenge).toBe(createHash("sha256").update(verifier).digest("base64url"));
    expect(challenge).toMatch(/^[A-Za-z0-9_-]{43}$/);

    const state = createOidcState();
    expect(state).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(state).not.toBe(createOidcState());

    const url = buildTelegramAuthorizationUrl({
      clientId: CLIENT_ID,
      redirectUri: "https://kino.example/api/auth/telegram/callback",
      origin: "https://kino.example",
      state,
      codeChallenge: challenge,
    });
    expect(url.origin + url.pathname).toBe(TELEGRAM_OIDC_AUTHORIZATION_ENDPOINT);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      response_type: "code",
      client_id: CLIENT_ID,
      redirect_uri: "https://kino.example/api/auth/telegram/callback",
      scope: "openid profile",
      state,
      code_challenge: challenge,
      code_challenge_method: "S256",
      origin: "https://kino.example",
    });
    expect(TELEGRAM_OIDC_STATE_TTL_MINUTES).toBe(10);
  });

  it("enables Telegram login by default and allows disabling it explicitly", () => {
    expect(isTelegramAuthEnabled({})).toBe(true);
    expect(isTelegramAuthEnabled({ TELEGRAM_AUTH_ENABLED: "true" })).toBe(true);
    expect(isTelegramAuthEnabled({ TELEGRAM_AUTH_ENABLED: "1" })).toBe(true);
    expect(isTelegramAuthEnabled({ TELEGRAM_AUTH_ENABLED: "false" })).toBe(false);
    expect(isTelegramAuthEnabled({ TELEGRAM_AUTH_ENABLED: "0" })).toBe(false);
    expect(isTelegramAuthEnabled({ TELEGRAM_AUTH_ENABLED: "no" })).toBe(false);
  });

  it("resolves OIDC credentials and callback URL from the public base URL", () => {
    const config = getTelegramOidcConfig({
      TELEGRAM_OIDC_CLIENT_ID: CLIENT_ID,
      TELEGRAM_OIDC_CLIENT_SECRET: "secret",
      PUBLIC_BASE_URL: "https://kino.example/some/path",
      NODE_ENV: "production",
    });
    expect(config).toEqual({
      clientId: CLIENT_ID,
      clientSecret: "secret",
      publicBaseUrl: "https://kino.example",
      origin: "https://kino.example",
      redirectUri: "https://kino.example/api/auth/telegram/callback",
    });

    expect(() => getTelegramOidcConfig({ PUBLIC_BASE_URL: "https://kino.example" }))
      .toThrowError(expect.objectContaining({ code: "not_configured" }));
    expect(() => getTelegramOidcConfig({
      TELEGRAM_OIDC_CLIENT_ID: CLIENT_ID,
      TELEGRAM_OIDC_CLIENT_SECRET: "secret",
      PUBLIC_BASE_URL: "http://localhost:3000",
      NODE_ENV: "production",
    })).toThrowError(expect.objectContaining({ code: "not_configured" }));
  });

  it("exchanges the authorization code with Basic auth and PKCE verifier", async () => {
    const fetchMock = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
      expect(String(url)).toBe("https://oauth.telegram.org/token");
      expect(init?.method).toBe("POST");
      expect(init?.headers).toMatchObject({
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": `Basic ${Buffer.from(`${CLIENT_ID}:client-secret`).toString("base64")}`,
      });
      const body = new URLSearchParams(String(init?.body));
      expect(Object.fromEntries(body)).toEqual({
        grant_type: "authorization_code",
        code: "telegram-code",
        redirect_uri: "https://kino.example/api/auth/telegram/callback",
        client_id: CLIENT_ID,
        code_verifier: "verifier-value",
      });
      return new Response(JSON.stringify({
        access_token: "access-token",
        token_type: "Bearer",
        expires_in: 3600,
        id_token: "signed.jwt.token",
      }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    const idToken = await exchangeTelegramCode({
      code: "telegram-code",
      codeVerifier: "verifier-value",
      redirectUri: "https://kino.example/api/auth/telegram/callback",
      clientId: CLIENT_ID,
      clientSecret: "client-secret",
      fetchImpl: fetchMock as unknown as typeof fetch,
    });
    expect(idToken).toBe("signed.jwt.token");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("treats Telegram JSON errors returned with HTTP 200 as token exchange failures", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ error: "invalid_grant" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    })) as unknown as typeof fetch;
    await expectOidcError(exchangeTelegramCode({
      code: "bad-code",
      codeVerifier: "verifier",
      redirectUri: "https://kino.example/api/auth/telegram/callback",
      clientId: CLIENT_ID,
      clientSecret: "secret",
      fetchImpl,
    }), "token_exchange_failed");
  });
});

describe("Telegram ID token verification", () => {
  it("verifies an RS256 ID token and maps the Telegram profile", async () => {
    const { privateKey, jwk } = rsaKey();
    const token = signJwt(claims(), privateKey, { alg: "RS256", kid: jwk.kid, typ: "JWT" });
    const result = await verifyTelegramIdToken(token, {
      clientId: CLIENT_ID,
      jwks: [jwk],
      now: () => NOW_MS,
    });
    expect(result.profile).toEqual({
      telegramId: "987654321",
      username: "johndoe",
      firstName: "John",
      lastName: "Doe",
    });
    expect(result.claims.aud).toBe(CLIENT_ID);
  });

  it("verifies ES256 and EdDSA ID tokens", async () => {
    const ec = ecKey();
    const ecToken = signJwt(claims(), ec.privateKey, { alg: "ES256", kid: ec.jwk.kid });
    await expect(verifyTelegramIdToken(ecToken, {
      clientId: CLIENT_ID,
      jwks: [ec.jwk],
      now: () => NOW_MS,
    })).resolves.toMatchObject({ profile: { telegramId: "987654321" } });

    const ed = edKey();
    const edToken = signJwt(claims(), ed.privateKey, { alg: "EdDSA", kid: ed.jwk.kid });
    await expect(verifyTelegramIdToken(edToken, {
      clientId: CLIENT_ID,
      jwks: [ed.jwk],
      now: () => NOW_MS,
    })).resolves.toMatchObject({ profile: { telegramId: "987654321" } });
  });

  it("accepts a string id claim and falls back to the full name", async () => {
    const { privateKey, jwk } = rsaKey();
    const token = signJwt(claims({
      id: "987654321",
      given_name: undefined,
      family_name: undefined,
      preferred_username: "@johndoe",
      name: "  John   Doe  ",
    }), privateKey, { alg: "RS256", kid: jwk.kid });
    const { profile } = await verifyTelegramIdToken(token, {
      clientId: CLIENT_ID,
      jwks: [jwk],
      now: () => NOW_MS,
    });
    expect(profile).toEqual({
      telegramId: "987654321",
      username: "johndoe",
      firstName: "John Doe",
      lastName: null,
    });
  });

  it("rejects wrong signatures, algorithms, issuer, audience and expired tokens", async () => {
    const { privateKey, jwk } = rsaKey();
    const other = rsaKey("other");
    const valid = signJwt(claims(), privateKey, { alg: "RS256", kid: jwk.kid });

    const tamperedPayload = valid.split(".");
    tamperedPayload[1] = Buffer.from(JSON.stringify(claims({ id: 1 }))).toString("base64url");
    await expectOidcError(verifyTelegramIdToken(tamperedPayload.join("."), {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_signature");

    const wrongKey = signJwt(claims(), other.privateKey, { alg: "RS256", kid: jwk.kid });
    await expectOidcError(verifyTelegramIdToken(wrongKey, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_signature");

    const unsupported = `${Buffer.from(JSON.stringify({ alg: "none", kid: jwk.kid })).toString("base64url")}.${valid.split(".")[1]}.`;
    await expectOidcError(verifyTelegramIdToken(unsupported, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token");

    const wrongIssuer = signJwt(claims({ iss: "https://example.com" }), privateKey, { alg: "RS256", kid: jwk.kid });
    await expectOidcError(verifyTelegramIdToken(wrongIssuer, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_claims");

    const wrongAudience = signJwt(claims({ aud: "999" }), privateKey, { alg: "RS256", kid: jwk.kid });
    await expectOidcError(verifyTelegramIdToken(wrongAudience, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_claims");

    const expired = signJwt(claims({ exp: NOW_SECONDS - 1 }), privateKey, { alg: "RS256", kid: jwk.kid });
    await expectOidcError(verifyTelegramIdToken(expired, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_claims");

    const noUserId = signJwt(claims({ id: undefined }), privateKey, { alg: "RS256", kid: jwk.kid });
    await expectOidcError(verifyTelegramIdToken(noUserId, {
      clientId: CLIENT_ID, jwks: [jwk], now: () => NOW_MS,
    }), "invalid_id_token_claims");
  });

  it("refreshes JWKS once when the token references a rotated key", async () => {
    const old = rsaKey("old-key");
    const fresh = rsaKey("new-key");
    const token = signJwt(claims(), fresh.privateKey, { alg: "RS256", kid: fresh.jwk.kid });
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      keys: fetchMock.mock.calls.length === 1 ? [old.jwk] : [old.jwk, fresh.jwk],
    }), { status: 200, headers: { "Content-Type": "application/json" } }));

    const result = await verifyTelegramIdToken(token, {
      clientId: CLIENT_ID,
      fetchImpl: fetchMock as unknown as typeof fetch,
      now: () => NOW_MS,
    });
    expect(result.profile.telegramId).toBe("987654321");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
