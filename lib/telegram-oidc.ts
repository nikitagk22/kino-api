import {
  createHash,
  createPublicKey,
  randomBytes,
  verify as verifySignature,
  type JsonWebKey,
} from "node:crypto";

export const TELEGRAM_OIDC_ISSUER = "https://oauth.telegram.org";
export const TELEGRAM_OIDC_AUTHORIZATION_ENDPOINT = `${TELEGRAM_OIDC_ISSUER}/auth`;
export const TELEGRAM_OIDC_TOKEN_ENDPOINT = `${TELEGRAM_OIDC_ISSUER}/token`;
export const TELEGRAM_OIDC_JWKS_ENDPOINT = `${TELEGRAM_OIDC_ISSUER}/.well-known/jwks.json`;
export const TELEGRAM_OIDC_SCOPE = "openid profile";
export const TELEGRAM_OIDC_STATE_COOKIE = "kino_tg_oidc_state";
export const TELEGRAM_OIDC_STATE_TTL_MINUTES = 10;

const JWKS_CACHE_MS = 10 * 60 * 1000;
const TOKEN_REQUEST_TIMEOUT_MS = 10_000;
const MAX_ID_TOKEN_LENGTH = 16_384;
const ALGORITHMS = ["RS256", "ES256", "EdDSA", "ES256K"] as const;
type TelegramOidcAlgorithm = (typeof ALGORITHMS)[number];

const ALGORITHM_KEYS: Record<TelegramOidcAlgorithm, { kty: string; crv?: string }> = {
  RS256: { kty: "RSA" },
  ES256: { kty: "EC", crv: "P-256" },
  ES256K: { kty: "EC", crv: "secp256k1" },
  EdDSA: { kty: "OKP", crv: "Ed25519" },
};

export type TelegramOidcErrorCode =
  | "not_configured"
  | "token_exchange_failed"
  | "jwks_unavailable"
  | "invalid_id_token"
  | "invalid_id_token_signature"
  | "invalid_id_token_claims";

export class TelegramOidcError extends Error {
  constructor(public readonly code: TelegramOidcErrorCode, message: string) {
    super(message);
    this.name = "TelegramOidcError";
  }
}

export interface TelegramOidcConfig {
  clientId: string;
  clientSecret: string;
  publicBaseUrl: string;
  origin: string;
  redirectUri: string;
}

export interface TelegramProfile {
  telegramId: string;
  username: string | null;
  firstName: string | null;
  lastName: string | null;
}

export interface TelegramIdTokenClaims {
  iss: string;
  aud: string | string[];
  sub: string;
  iat: number;
  exp: number;
  id?: number | string;
  name?: string;
  given_name?: string;
  family_name?: string;
  preferred_username?: string;
  picture?: string;
  [claim: string]: unknown;
}

interface Jwk extends JsonWebKey {
  kid?: string;
  alg?: string;
  use?: string;
  key_ops?: string[];
}

let cachedJwks: { keys: Jwk[]; fetchedAt: number } | null = null;

export function resetTelegramJwksCacheForTests(): void {
  cachedJwks = null;
}

export function isTelegramAuthEnabled(env: Record<string, string | undefined> = process.env): boolean {
  const raw = env.TELEGRAM_AUTH_ENABLED?.trim().toLowerCase();
  return raw === undefined || raw === "" || raw === "true" || raw === "1" || raw === "yes";
}

export function getTelegramOidcConfig(env: Record<string, string | undefined> = process.env): TelegramOidcConfig {
  const clientId = env.TELEGRAM_OIDC_CLIENT_ID?.trim();
  const clientSecret = env.TELEGRAM_OIDC_CLIENT_SECRET?.trim();
  const rawBaseUrl = env.PUBLIC_BASE_URL?.trim();
  if (!clientId) throw new TelegramOidcError("not_configured", "TELEGRAM_OIDC_CLIENT_ID is missing");
  if (!clientSecret) throw new TelegramOidcError("not_configured", "TELEGRAM_OIDC_CLIENT_SECRET is missing");
  if (!rawBaseUrl) throw new TelegramOidcError("not_configured", "PUBLIC_BASE_URL is missing");

  let base: URL;
  try {
    base = new URL(rawBaseUrl);
  } catch {
    throw new TelegramOidcError("not_configured", "PUBLIC_BASE_URL is invalid");
  }
  if (base.protocol !== "https:" && env.NODE_ENV === "production" && env.ALLOW_INSECURE_HTTP !== "true") {
    throw new TelegramOidcError("not_configured", "PUBLIC_BASE_URL must use HTTPS");
  }
  if (base.protocol !== "https:" && base.protocol !== "http:") {
    throw new TelegramOidcError("not_configured", "PUBLIC_BASE_URL must use HTTP or HTTPS");
  }

  const origin = base.origin;
  const redirectUri = new URL("/api/auth/telegram/callback", origin).toString();
  return {
    clientId,
    clientSecret,
    publicBaseUrl: origin,
    origin,
    redirectUri,
  };
}

export function createPkcePair() {
  // RFC 7636 allows 43-128 characters; 48 random bytes encode to 64 base64url chars.
  const verifier = randomBytes(48).toString("base64url");
  const challenge = createHash("sha256").update(verifier).digest("base64url");
  return { verifier, challenge };
}

export function createOidcState() {
  return randomBytes(32).toString("base64url");
}

export function buildTelegramAuthorizationUrl(input: {
  clientId: string;
  redirectUri: string;
  origin: string;
  state: string;
  codeChallenge: string;
}) {
  const url = new URL(TELEGRAM_OIDC_AUTHORIZATION_ENDPOINT);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", input.clientId);
  url.searchParams.set("redirect_uri", input.redirectUri);
  url.searchParams.set("scope", TELEGRAM_OIDC_SCOPE);
  url.searchParams.set("state", input.state);
  url.searchParams.set("code_challenge", input.codeChallenge);
  url.searchParams.set("code_challenge_method", "S256");
  // oauth.telegram.org currently requires the origin parameter and validates it
  // against the domains/URLs registered for the Login Widget in BotFather.
  url.searchParams.set("origin", input.origin);
  return url;
}

export async function exchangeTelegramCode(input: {
  code: string;
  codeVerifier: string;
  redirectUri: string;
  clientId: string;
  clientSecret: string;
  fetchImpl?: typeof fetch;
  tokenEndpoint?: string;
}): Promise<string> {
  const fetchImpl = input.fetchImpl ?? fetch;
  const body = new URLSearchParams({
    grant_type: "authorization_code",
    code: input.code,
    redirect_uri: input.redirectUri,
    client_id: input.clientId,
    code_verifier: input.codeVerifier,
  });
  const credentials = Buffer.from(`${input.clientId}:${input.clientSecret}`, "utf8").toString("base64");

  let response: Response;
  try {
    response = await fetchImpl(input.tokenEndpoint ?? TELEGRAM_OIDC_TOKEN_ENDPOINT, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": `Basic ${credentials}`,
        "Accept": "application/json",
      },
      body: body.toString(),
      cache: "no-store",
      signal: AbortSignal.timeout(TOKEN_REQUEST_TIMEOUT_MS),
    });
  } catch (cause) {
    throw new TelegramOidcError(
      "token_exchange_failed",
      `Telegram token request failed: ${cause instanceof Error ? cause.message : "network error"}`,
    );
  }

  let data: Record<string, unknown>;
  try {
    data = await response.json() as Record<string, unknown>;
  } catch {
    throw new TelegramOidcError("token_exchange_failed", `Telegram token endpoint returned non-JSON response (${response.status})`);
  }
  if (!response.ok || (typeof data.error === "string" && data.error)) {
    const error = typeof data.error === "string" ? data.error : `HTTP ${response.status}`;
    throw new TelegramOidcError("token_exchange_failed", `Telegram token endpoint rejected the request: ${error}`);
  }
  if (typeof data.id_token !== "string" || data.id_token.length === 0) {
    throw new TelegramOidcError("token_exchange_failed", "Telegram token response does not contain id_token");
  }
  return data.id_token;
}

function decodeJsonPart(part: string, label: string): unknown {
  try {
    const parsed = JSON.parse(Buffer.from(part, "base64url").toString("utf8")) as unknown;
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      throw new Error("not an object");
    }
    return parsed;
  } catch {
    throw new TelegramOidcError("invalid_id_token", `Telegram ID token has invalid ${label}`);
  }
}

function isAlgorithm(value: unknown): value is TelegramOidcAlgorithm {
  return typeof value === "string" && (ALGORITHMS as readonly string[]).includes(value);
}

function isUsableJwk(value: unknown): value is Jwk {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const key = value as Jwk;
  if (typeof key.kty !== "string") return false;
  if (key.use !== undefined && key.use !== "sig") return false;
  if (key.key_ops !== undefined && !key.key_ops.includes("verify")) return false;
  return true;
}

function keySupportsAlgorithm(key: Jwk, algorithm: TelegramOidcAlgorithm): boolean {
  const expected = ALGORITHM_KEYS[algorithm];
  if (key.kty !== expected.kty) return false;
  if (expected.crv && key.crv !== expected.crv) return false;
  if (key.alg !== undefined && key.alg !== algorithm) return false;
  return true;
}

function verifyJwtSignature(
  signingInput: string,
  signature: Buffer,
  key: Jwk,
  algorithm: TelegramOidcAlgorithm,
): boolean {
  try {
    const publicKey = createPublicKey({ key, format: "jwk" });
    const data = Buffer.from(signingInput, "ascii");
    if (algorithm === "RS256") {
      return verifySignature("sha256", data, publicKey, signature);
    }
    if (algorithm === "EdDSA") {
      return verifySignature(null, data, publicKey, signature);
    }
    return verifySignature(
      "sha256",
      data,
      { key: publicKey, dsaEncoding: "ieee-p1363" },
      signature,
    );
  } catch {
    return false;
  }
}

async function fetchJwks(fetchImpl: typeof fetch, forceRefresh = false): Promise<Jwk[]> {
  const now = Date.now();
  if (!forceRefresh && cachedJwks && now - cachedJwks.fetchedAt < JWKS_CACHE_MS) {
    return cachedJwks.keys;
  }
  let response: Response;
  try {
    response = await fetchImpl(TELEGRAM_OIDC_JWKS_ENDPOINT, {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(TOKEN_REQUEST_TIMEOUT_MS),
    });
  } catch (cause) {
    throw new TelegramOidcError(
      "jwks_unavailable",
      `Telegram JWKS request failed: ${cause instanceof Error ? cause.message : "network error"}`,
    );
  }
  if (!response.ok) {
    throw new TelegramOidcError("jwks_unavailable", `Telegram JWKS endpoint returned HTTP ${response.status}`);
  }
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new TelegramOidcError("jwks_unavailable", "Telegram JWKS endpoint returned non-JSON response");
  }
  const keys = typeof data === "object" && data !== null && Array.isArray((data as { keys?: unknown }).keys)
    ? (data as { keys: unknown[] }).keys.filter(isUsableJwk)
    : [];
  if (keys.length === 0) {
    throw new TelegramOidcError("jwks_unavailable", "Telegram JWKS response has no usable keys");
  }
  cachedJwks = { keys, fetchedAt: now };
  return keys;
}

function normalizeClaimText(value: unknown, maxLength: number): string | null {
  if (typeof value !== "string") return null;
  const normalized = value.replace(/\s+/g, " ").trim().slice(0, maxLength);
  return normalized || null;
}

function normalizeUsername(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const username = value.trim().replace(/^@/, "");
  return /^[A-Za-z0-9_]{1,64}$/.test(username) ? username : null;
}

function normalizeTelegramId(value: unknown): string {
  if (typeof value === "number" && Number.isSafeInteger(value) && value > 0) {
    return String(value);
  }
  if (typeof value === "string" && /^[1-9]\d{0,19}$/.test(value)) {
    return BigInt(value).toString();
  }
  throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token does not contain a valid user id claim");
}

function profileFromClaims(payload: TelegramIdTokenClaims): TelegramProfile {
  const normalizedName = normalizeClaimText(payload.name, 128);
  const givenName = normalizeClaimText(payload.given_name, 128);
  const familyName = normalizeClaimText(payload.family_name, 128);
  return {
    telegramId: normalizeTelegramId(payload.id),
    username: normalizeUsername(payload.preferred_username),
    firstName: givenName ?? normalizedName,
    lastName: familyName,
  };
}

export async function verifyTelegramIdToken(
  idToken: string,
  options: {
    clientId: string;
    jwks?: Jwk[];
    fetchImpl?: typeof fetch;
    now?: () => number;
  },
): Promise<{ profile: TelegramProfile; claims: TelegramIdTokenClaims }> {
  if (!idToken || idToken.length > MAX_ID_TOKEN_LENGTH) {
    throw new TelegramOidcError("invalid_id_token", "Telegram ID token is missing or too large");
  }
  const parts = idToken.split(".");
  if (parts.length !== 3 || parts.some((part) => !part || !/^[A-Za-z0-9_-]+$/.test(part))) {
    throw new TelegramOidcError("invalid_id_token", "Telegram ID token is not a valid JWS");
  }
  const [encodedHeader, encodedPayload, encodedSignature] = parts;
  const header = decodeJsonPart(encodedHeader, "header") as { alg?: unknown; kid?: unknown };
  if (!isAlgorithm(header.alg)) {
    throw new TelegramOidcError("invalid_id_token", "Telegram ID token uses an unsupported algorithm");
  }
  if (header.kid !== undefined && typeof header.kid !== "string") {
    throw new TelegramOidcError("invalid_id_token", "Telegram ID token has an invalid key id");
  }
  const algorithm = header.alg;
  const kid = header.kid;
  const payload = decodeJsonPart(encodedPayload, "payload") as Partial<TelegramIdTokenClaims>;
  const signature = Buffer.from(encodedSignature, "base64url");

  const fetchImpl = options.fetchImpl ?? fetch;
  let keys = options.jwks;
  let refreshed = Boolean(options.jwks);
  const findCandidates = (source: Jwk[]) =>
    source.filter((key) => keySupportsAlgorithm(key, algorithm) && (kid === undefined || key.kid === kid));

  let candidates = findCandidates(keys ?? await fetchJwks(fetchImpl));
  if (candidates.length === 0 && !refreshed) {
    keys = await fetchJwks(fetchImpl, true);
    refreshed = true;
    candidates = findCandidates(keys);
  }
  const signingInput = `${encodedHeader}.${encodedPayload}`;
  const verified = candidates.some((key) => verifyJwtSignature(signingInput, signature, key, algorithm));
  if (!verified) {
    throw new TelegramOidcError("invalid_id_token_signature", "Telegram ID token signature verification failed");
  }

  const nowMs = (options.now ?? Date.now)();
  const nowSeconds = Math.floor(nowMs / 1000);
  if (payload.iss !== TELEGRAM_OIDC_ISSUER) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token issuer does not match");
  }
  const audiences = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
  if (!audiences.some((audience) => String(audience) === String(options.clientId))) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token audience does not match client_id");
  }
  if (typeof payload.sub !== "string" || payload.sub.length === 0) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token is missing the subject claim");
  }
  if (typeof payload.iat !== "number" || !Number.isFinite(payload.iat) || payload.iat > nowSeconds + 300) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token has an invalid issued-at time");
  }
  if (typeof payload.exp !== "number" || !Number.isFinite(payload.exp) || payload.exp <= nowSeconds) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token is expired");
  }
  if (payload.nbf !== undefined && (typeof payload.nbf !== "number" || !Number.isFinite(payload.nbf) || payload.nbf > nowSeconds + 60)) {
    throw new TelegramOidcError("invalid_id_token_claims", "Telegram ID token is not valid yet");
  }

  const claims = payload as TelegramIdTokenClaims;
  return { profile: profileFromClaims(claims), claims };
}
