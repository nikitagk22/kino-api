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

export function isAllowedMutationOrigin(request: OriginRequest) {
  const rawOrigin = request.headers.get("origin");
  if (!rawOrigin) return true;

  let originHost: string;
  try {
    originHost = new URL(rawOrigin).host.toLowerCase();
  } catch {
    return false;
  }

  const allowedHosts = new Set<string>();
  addCandidateHost(allowedHosts, request.nextUrl.origin);
  addCandidateHost(allowedHosts, process.env.PUBLIC_BASE_URL);

  const host = firstHeaderValue(request.headers.get("x-forwarded-host"))
    ?? firstHeaderValue(request.headers.get("host"));
  addCandidateHost(allowedHosts, host);

  return allowedHosts.has(originHost);
}
