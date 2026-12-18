import { onRequestPost } from "../functions/api/v1/market-risk/ingest.js";

import { refreshPublicQuotes } from "./public-quotes.js";

export default {
  async scheduled(controller, env) {
    await refreshPublicQuotes(env, controller.scheduledTime);
  },
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/api/v1/market-risk/ingest") {
      return new Response("Not found.", { status: 404 });
    }
    if (request.method !== "POST") {
      return new Response("Method not allowed.", {
        status: 405,
        headers: { allow: "POST" },
      });
    }
    return onRequestPost({ request, env });
  },
};
