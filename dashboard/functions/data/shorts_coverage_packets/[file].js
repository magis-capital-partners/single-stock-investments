// Keep the original hash-verified URLs when the deploy groups small packets.
// The root middleware authenticates requests before any asset read.
export async function onRequest({ request, data, env, params }) {
  if (data?.humanViewer?.role !== "owner") return new Response(null, { status: 403 });
  if (!["GET", "HEAD"].includes(request.method)) return new Response(null, { status: 405 });
  const name = params.file;
  if (typeof name !== "string" || !/^[a-f0-9]{24}\.json$/.test(name)) {
    return new Response(null, { status: 404 });
  }
  const url = new URL("/data/shorts_coverage_bundles/" + name.slice(0, 2) + ".json", request.url);
  const response = await env.ASSETS.fetch(url);
  if (!response.ok) return new Response(null, { status: response.status === 404 ? 404 : 502 });
  const packets = await response.json().catch(() => null);
  if (!packets || typeof packets !== "object" || Array.isArray(packets)) {
    return new Response(null, { status: 502 });
  }
  const content = packets[name];
  if (typeof content !== "string") return new Response(null, { status: 404 });
  return new Response(request.method === "HEAD" ? null : content, {
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "private, no-store" },
  });
}
