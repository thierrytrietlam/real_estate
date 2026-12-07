// Private site at https://thierrylam.fr/real_estate: HTTP Basic auth in front of the static export.
// The login lives only in the Worker's secrets AUTH_USER and AUTH_PASSWORD (set from GitHub
// secrets by .github/workflows/deploy-site.yml): never in the repo, the build or the page.
// Only the default export: the runtime rejects any other named export of the main module.
import { authorized } from "./auth.mjs";

const PREFIX = "/real_estate";
const CHALLENGE = 'Basic realm="Prix immobiliers", charset="UTF-8"';

export default {
  async fetch(request, env) {
    // fail closed: a deploy that lost its secrets serves nothing
    if (!env.AUTH_USER || !env.AUTH_PASSWORD) {
      return new Response("Site non configuré.", { status: 503, headers: { "Cache-Control": "no-store" } });
    }
    if (!(await authorized(request.headers.get("Authorization"), env.AUTH_USER, env.AUTH_PASSWORD))) {
      return new Response("Authentification requise.", {
        status: 401,
        headers: { "WWW-Authenticate": CHALLENGE, "Cache-Control": "no-store" },
      });
    }
    const url = new URL(request.url);
    if (url.pathname === PREFIX) return Response.redirect(`${url.origin}${PREFIX}/${url.search}`, 301);
    // the export is built with basePath /real_estate, but its files sit at the root of ./out
    url.pathname = url.pathname.slice(PREFIX.length) || "/";
    const asset = await env.ASSETS.fetch(new Request(url, request));
    const response = new Response(asset.body, asset);
    response.headers.set("Cache-Control", "private, max-age=0, must-revalidate"); // no shared cache behind a login
    response.headers.set("X-Robots-Tag", "noindex, nofollow");
    return response;
  },
};
