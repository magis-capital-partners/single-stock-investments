import { privateJson, requirePortfolioViewer } from "../_lib/auth.js";

const KEY = "dashboard/compounder-desk/v1/desk.json";

// One private file: owner models, return targets, estimates, rates and what outside investors
// assume. _system/scripts/compounder_desk_channel.py writes it. The request selects nothing.
export async function onRequest(context) {
  const viewer = context.data?.humanViewer || await requirePortfolioViewer(context);
  if (viewer?.role !== "owner") return privateJson({ error: "Owner access required" }, 403);
  if (context.request.method !== "GET") return privateJson({ error: "Read only" }, 405);
  try {
    const file = await context.env.PRIVATE_ARTIFACTS?.get(KEY);
    if (!file) return privateJson({ error: "No owner models yet" }, 404);
    const desk = await file.json();
    if (desk?.schema !== "compounder-desk/1") throw Error();
    return privateJson(desk);
  } catch {
    return privateJson({ error: "Owner models unavailable" }, 503);
  }
}
