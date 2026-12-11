import { mkdtemp, mkdir, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it } from "vitest";
import {
  catalogSyncAuthorized,
  catalogSyncFile,
  catalogSyncManifest,
  catalogSyncServerEnabled,
  catalogSyncVersion,
} from "../lib/catalog-sync";

const originalKey = process.env.CATALOG_SYNC_EXPORT_KEY;
const originalKeyPrev = process.env.CATALOG_SYNC_EXPORT_KEY_PREV;
const originalDir = process.env.CATALOG_SYNC_EXPORT_DIR;
const originalServer = process.env.CATALOG_SYNC_SERVER_ENABLED;

afterEach(() => {
  for (const [name, value] of [
    ["CATALOG_SYNC_EXPORT_KEY", originalKey],
    ["CATALOG_SYNC_EXPORT_KEY_PREV", originalKeyPrev],
    ["CATALOG_SYNC_EXPORT_DIR", originalDir],
    ["CATALOG_SYNC_SERVER_ENABLED", originalServer],
  ] as const) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
});

function request(headers: Record<string, string> = {}) {
  return new NextRequest("http://localhost/api/v1/catalog-sync/manifest", { headers });
}

describe("catalog sync auth", () => {
  it("fails closed when no key is configured", () => {
    process.env.CATALOG_SYNC_EXPORT_KEY = "";
    expect(catalogSyncAuthorized(request())).toBe(false);
    expect(catalogSyncAuthorized(request({ "x-sync-key": "anything" }))).toBe(false);
  });

  it("does not accept the example placeholder as a sync key", () => {
    process.env.CATALOG_SYNC_EXPORT_KEY = "replace-with-catalog-sync-key";
    expect(catalogSyncAuthorized(request({ "x-sync-key": "replace-with-catalog-sync-key" }))).toBe(false);
    expect(catalogSyncAuthorized(request())).toBe(false);
  });

  it("requires the configured key", () => {
    process.env.CATALOG_SYNC_EXPORT_KEY = "secret";
    expect(catalogSyncAuthorized(request())).toBe(false);
    expect(catalogSyncAuthorized(request({ "x-sync-key": "wrong" }))).toBe(false);
    expect(catalogSyncAuthorized(request({ "x-sync-key": "secret" }))).toBe(true);
    expect(catalogSyncAuthorized(request({ authorization: "Bearer secret" }))).toBe(true);
  });

  it("accepts the previous key during rotation", () => {
    process.env.CATALOG_SYNC_EXPORT_KEY = "new-secret";
    process.env.CATALOG_SYNC_EXPORT_KEY_PREV = "old-secret";
    expect(catalogSyncAuthorized(request({ "x-sync-key": "new-secret" }))).toBe(true);
    expect(catalogSyncAuthorized(request({ "x-sync-key": "old-secret" }))).toBe(true);
    expect(catalogSyncAuthorized(request({ "x-sync-key": "wrong" }))).toBe(false);
  });
});

describe("catalog sync server switch", () => {
  it("is disabled unless CATALOG_SYNC_SERVER_ENABLED is truthy", () => {
    delete process.env.CATALOG_SYNC_SERVER_ENABLED;
    expect(catalogSyncServerEnabled()).toBe(false);
    process.env.CATALOG_SYNC_SERVER_ENABLED = "false";
    expect(catalogSyncServerEnabled()).toBe(false);
    process.env.CATALOG_SYNC_SERVER_ENABLED = "1";
    expect(catalogSyncServerEnabled()).toBe(true);
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    expect(catalogSyncServerEnabled()).toBe(true);
  });

  it("returns 403 from manifest and file routes when the server is off", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "false";
    process.env.CATALOG_SYNC_EXPORT_DIR = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    expect((await catalogSyncManifest()).status).toBe(403);
    expect((await catalogSyncVersion()).status).toBe(403);
    expect((await catalogSyncFile("catalog-test.json.gz")).status).toBe(403);
    await rm(process.env.CATALOG_SYNC_EXPORT_DIR, { recursive: true, force: true });
  });
});

describe("catalog sync files", () => {
  it("serves the manifest and change files", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    process.env.CATALOG_SYNC_EXPORT_KEY = "";
    process.env.CATALOG_SYNC_EXPORT_KEY_PREV = "";
    const directory = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    try {
      process.env.CATALOG_SYNC_EXPORT_DIR = directory;
      await writeFile(path.join(directory, "manifest.json"), JSON.stringify({ version: 1, files: [] }));
      await mkdir(path.join(directory, "files"));
      const payload = Buffer.from("gzip-bytes");
      await writeFile(path.join(directory, "files", "catalog-test.json.gz"), payload);

      const manifest = await catalogSyncManifest();
      expect(manifest.status).toBe(200);
      expect(manifest.headers.get("cache-control")).toBe("no-cache");
      expect(await manifest.json()).toEqual({ version: 1, files: [] });

      const file = await catalogSyncFile("catalog-test.json.gz");
      expect(file.status).toBe(200);
      expect(file.headers.get("cache-control")).toBe("public, max-age=86400, immutable");
      expect(Buffer.from(await file.arrayBuffer())).toEqual(payload);

      process.env.CATALOG_SYNC_EXPORT_KEY = "secret";
      const privateFile = await catalogSyncFile("catalog-test.json.gz");
      expect(privateFile.headers.get("cache-control")).toBe("private, max-age=86400, immutable");
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  });

  it("rejects traversal and missing files", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    const directory = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    try {
      process.env.CATALOG_SYNC_EXPORT_DIR = directory;
      expect((await catalogSyncFile("../secret")).status).toBe(400);
      expect((await catalogSyncFile("missing.json.gz")).status).toBe(404);
      expect((await catalogSyncManifest()).status).toBe(404);
      expect((await catalogSyncVersion()).status).toBe(404);
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  });

  it("rejects symlinks inside the files directory", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    process.env.CATALOG_SYNC_EXPORT_KEY = "";
    const directory = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    try {
      process.env.CATALOG_SYNC_EXPORT_DIR = directory;
      await mkdir(path.join(directory, "files"));
      const outside = path.join(directory, "outside.txt");
      await writeFile(outside, "secret");
      await symlink(outside, path.join(directory, "files", "link.json.gz"));
      expect((await catalogSyncFile("link.json.gz")).status).toBe(404);
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  });

  it("returns a tiny version and supports conditional requests", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    const directory = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    try {
      process.env.CATALOG_SYNC_EXPORT_DIR = directory;
      const manifest = {
        version: 1,
        generated_at: "2026-12-10T12:00:00+00:00",
        source_id: "11111111-1111-1111-1111-111111111111",
        latest_seq: 2,
        min_seq: 1,
        schema: { migrations: ["120", "121"], tables: {} },
        schema_hash: "source-schema-hash",
        files: [
          { name: "catalog-a.json.gz", sha256: "aaa", bytes: 10, rows: 1, created_at: "2026-12-10T10:00:00+00:00", export_seq: 1, prev_seq: 0 },
          { name: "catalog-b.json.gz", sha256: "bbb", bytes: 20, rows: 2, created_at: "2026-12-10T12:00:00+00:00", export_seq: 2, prev_seq: 1 },
        ],
      };
      await writeFile(path.join(directory, "manifest.json"), JSON.stringify(manifest));

      const version = await catalogSyncVersion();
      expect(version.status).toBe(200);
      expect(version.headers.get("cache-control")).toBe("no-cache");
      expect(await version.json()).toMatchObject({
        version: 1,
        source_id: "11111111-1111-1111-1111-111111111111",
        latest_seq: 2,
        min_seq: 1,
        files: 2,
        latest: { name: "catalog-b.json.gz", sha256: "bbb", rows: 2, export_seq: 2, prev_seq: 1 },
        retained_from: "2026-12-10T10:00:00+00:00",
        schema_hash: "source-schema-hash",
        migrations: ["120", "121"],
      });
      const etag = version.headers.get("etag");
      expect(etag).toBeTruthy();

      const versionRequest = new NextRequest("http://localhost/api/v1/catalog-sync/version", {
        headers: { "if-none-match": etag as string },
      });
      expect((await catalogSyncVersion(versionRequest)).status).toBe(304);

      const weakVersionRequest = new NextRequest("http://localhost/api/v1/catalog-sync/version", {
        headers: { "if-none-match": `W/${etag}` },
      });
      expect((await catalogSyncVersion(weakVersionRequest)).status).toBe(304);

      const manifestResponse = await catalogSyncManifest();
      const manifestEtag = manifestResponse.headers.get("etag");
      expect(manifestEtag).toBeTruthy();
      const manifestRequest = new NextRequest("http://localhost/api/v1/catalog-sync/manifest", {
        headers: { "if-none-match": manifestEtag as string },
      });
      expect((await catalogSyncManifest(manifestRequest)).status).toBe(304);
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  });

  it("computes a schema hash when the manifest has none", async () => {
    process.env.CATALOG_SYNC_SERVER_ENABLED = "true";
    const directory = await mkdtemp(path.join(tmpdir(), "catalog-sync-"));
    try {
      process.env.CATALOG_SYNC_EXPORT_DIR = directory;
      await writeFile(path.join(directory, "manifest.json"), JSON.stringify({
        version: 1,
        schema: { migrations: [], tables: { titles: { columns: [["id", "integer", false]], primary_key: ["id"] } } },
        files: [],
      }));
      const version = await catalogSyncVersion();
      const payload = await version.json() as { schema_hash: string; latest: unknown };
      expect(payload.schema_hash).toMatch(/^[0-9a-f]{64}$/);
      expect(payload.latest).toBeNull();
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  });
});
