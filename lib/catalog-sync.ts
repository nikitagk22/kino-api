import { createReadStream } from "node:fs";
import { lstat, readFile, realpath, stat } from "node:fs/promises";
import { createHash, timingSafeEqual } from "node:crypto";
import path from "node:path";
import { Readable } from "node:stream";
import { NextResponse, type NextRequest } from "next/server";
import { isPlaceholderSecret } from "./secret-validation";

const FILE_NAME = /^[A-Za-z0-9._-]+$/;

type ManifestCache = {
  key: string;
  raw: Buffer;
  parsed: Record<string, unknown>;
};

let manifestCache: ManifestCache | null = null;
let warnedEmptyKey = false;

function envFlag(name: string, fallback = false) {
  const value = process.env[name]?.trim().toLowerCase();
  if (!value) return fallback;
  return value === "1" || value === "true" || value === "yes" || value === "on";
}

/** Serving sync files is opt-in, independently of creating or consuming them. */
export function catalogSyncServerEnabled() {
  return envFlag("CATALOG_SYNC_SERVER_ENABLED", false);
}

function syncError(status: number, code: string, message: string) {
  return NextResponse.json(
    { error: { code, message } },
    { status, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" } },
  );
}

function exportDir() {
  return process.env.CATALOG_SYNC_EXPORT_DIR!.trim();
}

/**
 * The catalog sync endpoint is authenticated.  An empty or placeholder
 * CATALOG_SYNC_EXPORT_KEY is a configuration error, not a public mode.
 */
export function catalogSyncAuthorized(request: NextRequest) {
  const current = process.env.CATALOG_SYNC_EXPORT_KEY?.trim();
  const previous = process.env.CATALOG_SYNC_EXPORT_KEY_PREV?.trim();
  const expectedKeys = [current, previous].filter(
    (value): value is string => Boolean(value) && !isPlaceholderSecret(value),
  );
  if (!expectedKeys.length) {
    if (!warnedEmptyKey) {
      console.warn("[catalog-sync] CATALOG_SYNC_EXPORT_KEY is missing or a placeholder; refusing access");
      warnedEmptyKey = true;
    }
    return false;
  }
  const supplied = request.headers.get("x-sync-key")?.trim()
    || request.headers.get("authorization")?.replace(/^Bearer\s+/i, "").trim();
  if (!supplied) return false;
  const right = Buffer.from(supplied);
  return expectedKeys.some((expected) => {
    const left = Buffer.from(expected);
    return left.length === right.length && timingSafeEqual(left, right);
  });
}

async function readManifestCached() {
  const file = path.join(exportDir(), "manifest.json");
  const info = await stat(file);
  const key = `${info.ino}:${info.size}:${info.mtimeMs}`;
  if (manifestCache?.key === key) return manifestCache;
  const raw = await readFile(file);
  let parsed: Record<string, unknown>;
  try {
    parsed = JSON.parse(raw.toString("utf8")) as Record<string, unknown>;
  } catch (cause) {
    throw new SyntaxError(`catalog sync manifest is corrupt: ${(cause as Error).message}`);
  }
  manifestCache = { key, raw, parsed };
  return manifestCache;
}

function sha256(value: string | Buffer) {
  return createHash("sha256").update(value).digest("hex");
}

/** JSON with recursively sorted object keys, matching Python sort_keys=True. */
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0))
      .map(([key, item]) => `${JSON.stringify(key)}:${canonicalJson(item)}`);
    return `{${entries.join(",")}}`;
  }
  return JSON.stringify(value ?? null);
}

function manifestSchemaHash(manifest: Record<string, unknown>) {
  if (typeof manifest.schema_hash === "string" && manifest.schema_hash) return manifest.schema_hash;
  const schema = manifest.schema;
  if (!schema || typeof schema !== "object") return null;
  const tables = (schema as Record<string, unknown>).tables;
  if (!tables || typeof tables !== "object") return null;
  return sha256(canonicalJson({ tables }));
}

function etagMatches(request: NextRequest | undefined, etag: string) {
  const supplied = request?.headers.get("if-none-match")?.trim();
  if (!supplied) return false;
  if (supplied === "*") return true;
  // reverse proxies weaken ETags when they compress the response, and RFC
  // 9110 requires weak comparison for If-None-Match.
  const normalized = supplied
    .split(",")
    .map((value) => value.trim().replace(/^W\//, ""));
  return normalized.includes(etag);
}

function notModified(etag: string) {
  return new Response(null, {
    status: 304,
    headers: { ETag: etag, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff" },
  });
}

function fileCacheControl() {
  // File names are immutable.  A configured sync key makes the response
  // private so a shared proxy cannot serve it without authorisation.
  const keyed = Boolean(
    process.env.CATALOG_SYNC_EXPORT_KEY?.trim()
    || process.env.CATALOG_SYNC_EXPORT_KEY_PREV?.trim(),
  );
  return keyed
    ? "private, max-age=86400, immutable"
    : "public, max-age=86400, immutable";
}

export async function catalogSyncManifest(request?: NextRequest) {
  if (!catalogSyncServerEnabled()) {
    return syncError(403, "FORBIDDEN", "catalog sync server is disabled");
  }
  try {
    const cached = await readManifestCached();
    const etag = `"${sha256(cached.raw)}"`;
    if (etagMatches(request, etag)) return notModified(etag);
    return new Response(new Uint8Array(cached.raw), {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        ETag: etag,
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (cause) {
    if ((cause as NodeJS.ErrnoException).code === "ENOENT") {
      return syncError(404, "NOT_FOUND", "catalog sync manifest is not published yet");
    }
    if (cause instanceof SyntaxError) {
      return syncError(503, "BAD_MANIFEST", "catalog sync manifest is corrupt");
    }
    throw cause;
  }
}

/**
 * Tiny payload for frequent pollers.  It exposes the newest file hash and a
 * schema digest, so an hourly target can decide that nothing changed without
 * downloading the full manifest or any JSON file.
 */
export async function catalogSyncVersion(request?: NextRequest) {
  if (!catalogSyncServerEnabled()) {
    return syncError(403, "FORBIDDEN", "catalog sync server is disabled");
  }
  let manifest: Record<string, unknown>;
  try {
    manifest = (await readManifestCached()).parsed;
  } catch (cause) {
    if ((cause as NodeJS.ErrnoException).code === "ENOENT") {
      return syncError(404, "NOT_FOUND", "catalog sync manifest is not published yet");
    }
    if (cause instanceof SyntaxError) {
      return syncError(503, "BAD_MANIFEST", "catalog sync manifest is corrupt");
    }
    throw cause;
  }
  const files = Array.isArray(manifest.files) ? (manifest.files as Array<Record<string, unknown>>) : [];
  const hasSeq = files.some((entry) => entry.export_seq != null);
  const latest = files.length
    ? (hasSeq
        ? files.reduce((best, entry) => (
            Number(entry.export_seq ?? 0) >= Number(best.export_seq ?? 0) ? entry : best
          ))
        : files[files.length - 1])
    : null;
  const schema = manifest.schema && typeof manifest.schema === "object"
    ? (manifest.schema as Record<string, unknown>)
    : {};
  const latestSeq = typeof manifest.latest_seq === "number" ? manifest.latest_seq : null;
  const minSeq = typeof manifest.min_seq === "number" ? manifest.min_seq : null;
  const payload = {
    version: 1,
    generated_at: manifest.generated_at ?? null,
    source_id: manifest.source_id ?? null,
    latest_seq: latestSeq,
    min_seq: minSeq,
    files: files.length,
    latest: latest
      ? {
          name: latest.name ?? null,
          sha256: latest.sha256 ?? null,
          bytes: latest.bytes ?? null,
          rows: latest.rows ?? null,
          created_at: latest.created_at ?? null,
          export_seq: latest.export_seq ?? null,
          prev_seq: latest.prev_seq ?? null,
        }
      : null,
    retained_from: files[0]?.created_at ?? null,
    schema_hash: manifestSchemaHash(manifest),
    migrations: Array.isArray(schema.migrations) ? schema.migrations : [],
  };
  const body = JSON.stringify(payload);
  const etag = `"${sha256(body)}"`;
  if (etagMatches(request, etag)) return notModified(etag);
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ETag: etag,
      "Cache-Control": "no-cache",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

export async function catalogSyncFile(name: string) {
  if (!catalogSyncServerEnabled()) {
    return syncError(403, "FORBIDDEN", "catalog sync server is disabled");
  }
  if (!FILE_NAME.test(name) || name === "." || name === "..") {
    return syncError(400, "INVALID_REQUEST", "invalid catalog sync file name");
  }
  const directory = path.resolve(exportDir(), "files");
  const candidate = path.resolve(directory, name);
  if (!candidate.startsWith(directory + path.sep)) {
    return syncError(400, "INVALID_REQUEST", "invalid catalog sync file path");
  }
  let filePath: string;
  let file;
  try {
    const link = await lstat(candidate);
    if (link.isSymbolicLink() || !link.isFile()) {
      return syncError(404, "NOT_FOUND", "catalog sync file not found");
    }
    const realDirectory = await realpath(directory);
    filePath = await realpath(candidate);
    if (!filePath.startsWith(realDirectory + path.sep)) {
      return syncError(400, "INVALID_REQUEST", "invalid catalog sync file path");
    }
    file = await stat(filePath);
  } catch (cause) {
    if ((cause as NodeJS.ErrnoException).code === "ENOENT") {
      return syncError(404, "NOT_FOUND", "catalog sync file not found");
    }
    throw cause;
  }
  if (!file.isFile()) {
    return syncError(404, "NOT_FOUND", "catalog sync file not found");
  }
  const stream = Readable.toWeb(createReadStream(filePath)) as unknown as ReadableStream;
  return new Response(stream, {
    status: 200,
    headers: {
      "Content-Type": "application/gzip",
      "Content-Length": String(file.size),
      "Cache-Control": fileCacheControl(),
      "X-Content-Type-Options": "nosniff",
    },
  });
}
