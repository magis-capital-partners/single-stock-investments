import { privateJson, requirePortfolioViewer } from "../_lib/auth.js";

const prefix = "dashboard/compounder-studies/v1/";

// Only the current index selects an exhibit. Never use a request as a bucket key.
export async function onRequest(context) {
  const viewer = context.data?.humanViewer || await requirePortfolioViewer(context);
  if (viewer?.role !== "owner") return privateJson({ error: "Owner access required" }, 403);
  if (context.request.method !== "GET") return privateJson({ error: "Read only" }, 405);
  const parts = new URL(context.request.url).searchParams.getAll("part");
  const [part] = parts;
  if (parts.length !== 1 || !/^(index|[1-9][0-9]{0,3})$/.test(part)) {
    return privateJson({ error: "Invalid study" }, 400);
  }
  const bucket = context.env.PRIVATE_ARTIFACTS;
  try {
    const file = await bucket?.get(prefix + "index.json");
    if (!file) return privateJson({ error: "No live index" }, 404);
    const index = await file.json();
    if (index.schema !== "compounder-index/1" || !Array.isArray(index.studies)) throw Error();
    if (part === "index") return privateJson(index);
    const row = index.studies.find(s => s.part === Number(part));
    if (!row) return privateJson({ error: "Unknown study" }, 404);
    if (!/^[0-9a-f]{64}$/.test(row.sha256)) throw Error();
    const exhibit = await bucket.get(prefix + row.sha256 + ".json");
    if (!exhibit) throw Error();
    return new Response(exhibit.body, { headers: privateJson({}).headers });
  } catch {
    return privateJson({ error: "Study unavailable" }, 503);
  }
}
