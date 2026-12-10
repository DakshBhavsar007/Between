import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import {
  PRERENDER_ROUTES,
  injectSeoAndAppIntoHtml,
} from "../src/seo/routeMeta.js";

const frontendRoot = path.resolve(import.meta.dirname, "..");
const distDir = path.join(frontendRoot, "dist");
const ssrDir = path.join(frontendRoot, ".prerender-ssr");

function installSafeNodeShims() {
  const createStorage = () => {
    const store = new Map();
    return {
      getItem: (k) => (store.has(String(k)) ? store.get(String(k)) : null),
      setItem: (k, v) => store.set(String(k), String(v)),
      removeItem: (k) => store.delete(String(k)),
      clear: () => store.clear(),
      key: (i) => Array.from(store.keys())[i] ?? null,
      get length() {
        return store.size;
      },
    };
  };

  if (!globalThis.localStorage) {
    globalThis.localStorage = createStorage();
  }
  if (!globalThis.sessionStorage) {
    globalThis.sessionStorage = createStorage();
  }
}

function buildNeutralSpaFallbackHtml(templateHtml) {
  // Neutral shell for non-prerendered dynamic/auth/404 routes so they never
  // inherit homepage body HTML or a conflicting homepage canonical tag.
  return templateHtml
    .replace(/<link\s+rel="canonical"[^>]*\/?>\s*/gi, "")
    .replace(/<meta\s+name="robots"[^>]*\/?>\s*/gi, "")
    .replace(/<meta\s+property="og:url"[^>]*\/?>\s*/gi, "")
    .replace(/<title>[\s\S]*?<\/title>/i, "<title>Between</title>");
}

async function run() {
  installSafeNodeShims();

  const templatePath = path.join(distDir, "index.html");
  if (!fs.existsSync(templatePath)) {
    throw new Error(`Client build missing at ${templatePath}`);
  }
  const templateHtml = fs.readFileSync(templatePath, "utf8");

  // Save neutral SPA shell BEFORE overwriting dist/index.html with prerendered homepage
  const spaFallbackPath = path.join(distDir, "_spa.html");
  fs.writeFileSync(spaFallbackPath, buildNeutralSpaFallbackHtml(templateHtml), "utf8");

  const entries = fs.readdirSync(ssrDir);
  const entryFile = entries.find((name) => /^entry-prerender\.(?:m?js|cjs)$/.test(name));
  if (!entryFile) {
    throw new Error(`SSR entry bundle not found in ${ssrDir}: ${entries.join(", ")}`);
  }

  const ssrModule = await import(pathToFileURL(path.join(ssrDir, entryFile)).href);
  const { renderRoute } = ssrModule;

  const summary = [];
  for (const route of PRERENDER_ROUTES) {
    const { appHtml, seo } = renderRoute(route);

    if (!appHtml || appHtml.trim().length === 0) {
      throw new Error(`Prerender produced empty HTML for route "${route}"`);
    }
    if (appHtml.includes("Loading Between...")) {
      throw new Error(`Prerender hit Suspense loading fallback on route "${route}"`);
    }
    if (!/<h1[\s>]/i.test(appHtml)) {
      throw new Error(`Prerender missing <h1> heading on route "${route}"`);
    }

    const finalHtml = injectSeoAndAppIntoHtml(templateHtml, seo, appHtml);
    const outPath =
      route === "/"
        ? path.join(distDir, "index.html")
        : path.join(distDir, `${route.replace(/^\//, "")}.html`);

    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    fs.writeFileSync(outPath, finalHtml, "utf8");

    summary.push({
      route,
      file: path.relative(distDir, outPath).replace(/\\/g, "/"),
      bytes: Buffer.byteLength(finalHtml, "utf8"),
      canonical: seo.canonicalUrl,
    });
  }

  fs.rmSync(ssrDir, { recursive: true, force: true });

  console.log("Static prerendering complete (plus dist/_spa.html fallback):");
  for (const item of summary) {
    console.log(`  ${item.route} -> dist/${item.file} (${item.bytes} bytes) [${item.canonical}]`);
  }
}

run().catch((err) => {
  console.error("Prerender failed:", err);
  fs.rmSync(ssrDir, { recursive: true, force: true });
  process.exit(1);
});
