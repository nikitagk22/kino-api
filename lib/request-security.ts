interface OriginRequest {
  headers: Headers;
  nextUrl: URL;
}

function firstHeaderValue(value: string | null) {
  return value?.split(",")[0]?.trim() || null;
}

function addCandidateHost(target: Set<string>, value: string | null | undefined) {
  if (!value) return;
  try {
    const formatted = value.includes("://") ? value : `http://${value}`;
    const parsed = new URL(formatted);
    target.add(parsed.host.toLowerCase());
  } catch {
    /* Invalid candidates are ignored. */
  }
}

function isBrowserLikeWithoutFetchMetadata(headers: Headers): boolean {
  if (headers.has("sec-fetch-mode") || headers.has("sec-fetch-dest") || headers.has("sec-fetch-user")) {
    return true;
  }
  const userAgent = headers.get("user-agent") ?? "";
  return /\bMozilla\//i.test(userAgent) || /\b(?:Chrome|Safari|Firefox|Edg)\//i.test(userAgent);
}

export function isAllowedMutationOrigin(request: OriginRequest) {
  const headers = request.headers;
  const rawOrigin = headers.get("origin");
  const fetchSite = firstHeaderValue(headers.get("sec-fetch-site"))?.toLowerCase() ?? null;

  if (!rawOrigin) {
    // Browser mutations must prove same-origin either with Origin or with
    // Fetch Metadata. CLI/API clients that send neither header remain supported.
    if (fetchSite) return fetchSite === "same-origin";
    if (isBrowserLikeWithoutFetchMetadata(headers)) return false;
    return true;
  }

  if (fetchSite && fetchSite !== "same-origin") return false;

  let originHost: string;
  try {
    const parsedOrigin = new URL(rawOrigin);
    if (parsedOrigin.protocol !== "http:" && parsedOrigin.protocol !== "https:") return false;
    originHost = parsedOrigin.host.toLowerCase();
  } catch {
    return false;
  }

  const allowedHosts = new Set<string>();
  addCandidateHost(allowedHosts, request.nextUrl.origin);
  const publicUrl = process.env.PUBLIC_BASE_URL?.trim();
  if (publicUrl) {
    addCandidateHost(allowedHosts, publicUrl);
  } else {
    // Compatibility for local deployments without PUBLIC_BASE_URL. Production
    // requires PUBLIC_BASE_URL, so Host/X-Forwarded-Host are not trusted there.
    addCandidateHost(allowedHosts, firstHeaderValue(headers.get("x-forwarded-host")));
    addCandidateHost(allowedHosts, firstHeaderValue(headers.get("host")));
  }

  return allowedHosts.has(originHost);
}
