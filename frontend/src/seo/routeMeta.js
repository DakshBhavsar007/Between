export const SITE_NAME = "Between";
export const SITE_URL = "https://between.indevs.in";
export const DEFAULT_OG_IMAGE = `${SITE_URL}/assets/hero-image.png`;
export const DEFAULT_OG_IMAGE_ALT = "Between AI Resume Builder, ATS Resume Checker, and Recruiting Platform";

const DEFAULT_META = {
  title: "Between — AI Resume Analyzer, Screening & ATS Recruiter Platform",
  description:
    "Between is an AI resume analyzer and multi-agent recruiting platform. Screen resumes, check ATS compatibility, build ATS-friendly resumes, and match candidates accurately.",
  keywords:
    "Between, AI Resume Analyzer, AI Resume Builder, ATS Resume Checker, ATS Friendly Resume, Resume Optimization Tool, AI Recruiting Platform",
  robots: "index, follow",
  ogType: "website",
  ogImage: DEFAULT_OG_IMAGE,
  ogImageAlt: DEFAULT_OG_IMAGE_ALT,
};

export const INDEXABLE_PUBLIC_ROUTES = {
  "/": {
    canonicalPath: "/",
    title: "Between — AI Resume Analyzer, Screening & ATS Recruiter Platform",
    description:
      "Between is an AI resume analyzer and multi-agent recruiting platform. Screen resumes, evaluate ATS compatibility, optimize resumes, and shortlist top talent fast.",
    keywords:
      "Between, AI Resume Analyzer, Resume Optimization Tool, AI resume screening, ATS score, recruiting platform",
    robots: "index, follow",
    ogType: "website",
    ogImage: `${SITE_URL}/assets/hero-image.png`,
    ogImageAlt: "Between AI Resume Analyzer and Multi-Agent Recruiting Dashboard",
    changefreq: "weekly",
    priority: "1.0",
    jsonLd: [
      {
        "@context": "https://schema.org",
        "@type": "Organization",
        name: "Between",
        url: SITE_URL,
        logo: `${SITE_URL}/favicon.svg`,
        description:
          "AI-powered resume analyzer, ATS resume builder, career matching portal, and developer resume intelligence platform.",
      },
      {
        "@context": "https://schema.org",
        "@type": "WebSite",
        name: "Between",
        url: SITE_URL,
      },
      {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        name: "Between AI Resume & Recruiting Platform",
        applicationCategory: "BusinessApplication",
        operatingSystem: "Web",
        url: SITE_URL,
        description:
          "Multi-agent AI resume analyzer, ATS resume checker, and automated candidate evaluation platform.",
      },
    ],
  },
  "/resume-builder": {
    canonicalPath: "/resume-builder",
    title: "AI Resume Builder & Free ATS Resume Checker | Between",
    description:
      "Create an ATS friendly resume with Between's AI Resume Builder and ATS Resume Checker. Choose from 7 structured templates, scan keyword gaps, and export clean PDFs.",
    keywords:
      "AI Resume Builder, ATS Resume Checker, ATS Friendly Resume, Resume Optimization Tool, free resume builder, ATS scanner",
    robots: "index, follow",
    ogType: "website",
    ogImage: `${SITE_URL}/assets/how-it-works.png`,
    ogImageAlt: "Between AI Resume Builder and ATS Resume Checker Templates",
    changefreq: "weekly",
    priority: "0.9",
    jsonLd: {
      "@context": "https://schema.org",
      "@type": "WebApplication",
      name: "Between AI Resume Builder & ATS Resume Checker",
      applicationCategory: "ProductivityApplication",
      operatingSystem: "Web",
      url: `${SITE_URL}/resume-builder`,
      description:
        "Build ATS-friendly resumes with structured templates, live ATS score checks, and AI bullet optimization.",
    },
  },
  "/jobs": {
    canonicalPath: "/jobs",
    title: "AI Career Portal, Resume Tools & Tech Jobs | Between Jobs",
    description:
      "Explore curated engineering, product, and data jobs matched to your resume on Between. Discover hiring teams, track salary trends, and build ATS-friendly applications.",
    keywords:
      "Between Jobs, tech jobs, AI job matching, career portal, ATS friendly resume tools, hiring companies",
    robots: "index, follow",
    ogType: "website",
    ogImage: `${SITE_URL}/assets/hero-image.png`,
    ogImageAlt: "Between Career Portal and Curated Tech Jobs",
    changefreq: "daily",
    priority: "0.9",
    jsonLd: {
      "@context": "https://schema.org",
      "@type": "CollectionPage",
      name: "Between Career Portal & Job Matching",
      url: `${SITE_URL}/jobs`,
      isPartOf: { "@type": "WebSite", name: "Between", url: SITE_URL },
    },
  },
  "/jobs/search": {
    canonicalPath: "/jobs/search",
    title: "Search Open Tech & Product Jobs | Between Jobs",
    description:
      "Search open software engineering, frontend, backend, AI, and product jobs by location, workplace type, and required skills on Between.",
    keywords:
      "search jobs, software engineer jobs, remote tech jobs, AI engineering jobs, Between Jobs",
    robots: "index, follow",
    ogType: "website",
    changefreq: "daily",
    priority: "0.8",
  },
  "/jobs/companies": {
    canonicalPath: "/jobs/companies",
    title: "Hiring Companies & Verified Engineering Teams | Between",
    description:
      "Explore verified employers actively hiring on Between. Review company culture, open positions, work modes, and candidate experiences before applying.",
    keywords:
      "hiring companies, verified tech employers, company profiles, open roles, Between",
    robots: "index, follow",
    ogType: "website",
    changefreq: "daily",
    priority: "0.8",
  },
  "/jobs/trends": {
    canonicalPath: "/jobs/trends",
    title: "Tech Job Market Trends, Salary Benchmarks & Top Skills | Between",
    description:
      "Review real-time hiring trends, most requested technical skills, and salary benchmarks across active listings on the Between job marketplace.",
    keywords:
      "job market trends, tech salary benchmarks, in-demand skills, hiring analytics, Between",
    robots: "index, follow",
    ogType: "website",
    changefreq: "weekly",
    priority: "0.7",
  },
  "/developer": {
    canonicalPath: "/developer",
    title: "Resume Parsing & ATS Scoring API for Developers | Between API",
    description:
      "Integrate Between's Resume Parsing API, Candidate Evaluation Engine, and Embeddable Drop-In UI Widget into your ATS or recruiting workflow in minutes.",
    keywords:
      "resume parsing API, ATS scoring API, structured resume JSON API, developer recruiting API, Between API",
    robots: "index, follow",
    ogType: "website",
    ogImage: `${SITE_URL}/assets/developer-api.png`,
    ogImageAlt: "Between Developer Resume Parsing and Scoring API",
    changefreq: "weekly",
    priority: "0.8",
    jsonLd: {
      "@context": "https://schema.org",
      "@type": "SoftwareApplication",
      name: "Between Developer Resume Intelligence API",
      applicationCategory: "DeveloperApplication",
      operatingSystem: "Cloud API",
      url: `${SITE_URL}/developer`,
      description:
        "REST API for structured resume parsing, job-to-resume matching, candidate ranking, and webhooks.",
    },
  },
  "/about": {
    canonicalPath: "/about",
    title: "About Between — Calmer, Explainable AI Hiring & Resume Platform",
    description:
      "Learn how Between connects job seekers, recruiters, and developer teams through transparent AI resume analysis and structured talent matching.",
    keywords:
      "About Between, AI resume analysis mission, transparent hiring platform, ATS resume optimization",
    robots: "index, follow",
    ogType: "website",
    changefreq: "monthly",
    priority: "0.7",
  },
  "/contact": {
    canonicalPath: "/contact",
    title: "Contact Support & Help Center | Between",
    description:
      "Reach Between support for job seeker, recruiter, and API developer assistance. Submit a support ticket or track live responses directly.",
    keywords: "Between support, contact Between, help center, support ticket",
    robots: "index, follow",
    ogType: "website",
    changefreq: "monthly",
    priority: "0.5",
  },
  "/terms": {
    canonicalPath: "/terms",
    title: "Terms of Service | Between",
    description:
      "Read Between's Terms of Service covering account usage, AI resume parsing, employer workspaces, and developer API terms.",
    keywords: "Between terms of service, legal terms, platform agreement",
    robots: "index, follow",
    ogType: "website",
    changefreq: "monthly",
    priority: "0.4",
  },
  "/privacy": {
    canonicalPath: "/privacy",
    title: "Privacy Policy | Between",
    description:
      "Read Between's Privacy Policy detailing how resume data, candidate profiles, encryption, and account preferences are handled securely.",
    keywords: "Between privacy policy, resume data protection, GDPR, data security",
    robots: "index, follow",
    ogType: "website",
    changefreq: "monthly",
    priority: "0.4",
  },
  "/refund-policy": {
    canonicalPath: "/refund-policy",
    title: "Refund & Cancellation Policy | Between",
    description:
      "Understand subscription cancellations, API billing terms, and refund eligibility on Between.",
    keywords: "Between refund policy, cancellation policy, subscription billing",
    robots: "index, follow",
    ogType: "website",
    changefreq: "monthly",
    priority: "0.4",
  },
};

export const PRERENDER_ROUTES = Object.keys(INDEXABLE_PUBLIC_ROUTES);

const ALIAS_OR_NOINDEX_STATIC = {
  "/support": {
    canonicalPath: "/contact",
    title: "Support Portal & Appeals | Between",
    description:
      "Submit a support ticket or check ticket status with Between support.",
    robots: "noindex, follow",
  },
  "/careers": {
    canonicalPath: "/jobs",
    title: "Careers & Tech Jobs | Between",
    description: "Redirecting to Between Jobs career portal.",
    robots: "noindex, follow",
  },
  "/login": {
    title: "Recruiter Sign In | Between",
    description: "Sign in to your Between recruiter workspace.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
  "/register": {
    title: "Create Recruiter Account | Between",
    description: "Create a Between recruiter account.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
  "/jobs/login": {
    title: "Job Seeker Sign In | Between",
    description: "Sign in to your Between job seeker account.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
  "/jobs/register": {
    title: "Create Job Seeker Account | Between",
    description: "Create your Between job seeker account.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
  "/developer/login": {
    title: "Developer Portal Sign In | Between",
    description: "Sign in to your Between Developer API account.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
  "/developer/register": {
    title: "Get Your Developer API Key | Between",
    description: "Register for Between Developer API access.",
    robots: "noindex, nofollow",
    canonicalPath: null,
  },
};

const NOINDEX_PREFIXES = [
  "/auth/",
  "/dashboard",
  "/developer/portal",
  "/admin",
  "/test/",
  "/resume-builder/edit",
  "/jobs/dashboard",
  "/jobs/profile",
  "/jobs/following",
  "/jobs/upload-resume",
  "/jobs/apply",
  "/jobs/applications",
  "/jobs/resume",
  "/jobs/notifications",
  "/jobs/billing",
  "/jobs/mock-interview",
  "/developer/profile",
  "/forgot-password",
  "/reset-password",
  "/seeker/forgot-password",
  "/seeker/reset-password",
  "/developer/forgot-password",
  "/developer/reset-password",
];

export function normalizePathname(pathname = "/") {
  if (!pathname) return "/";
  const cleaned = pathname.split("?")[0].split("#")[0];
  if (cleaned.length > 1 && cleaned.endsWith("/")) {
    return cleaned.slice(0, -1);
  }
  return cleaned || "/";
}

export function buildCanonicalUrl(pathOrUrl) {
  if (pathOrUrl === null) return null;
  if (!pathOrUrl) return `${SITE_URL}/`;
  if (pathOrUrl.startsWith("http://") || pathOrUrl.startsWith("https://")) {
    return pathOrUrl;
  }
  const normalized = normalizePathname(pathOrUrl);
  return `${SITE_URL}${normalized === "/" ? "/" : normalized}`;
}

export function resolveRouteSeo(pathname = "/") {
  const path = normalizePathname(pathname);

  if (INDEXABLE_PUBLIC_ROUTES[path]) {
    const entry = INDEXABLE_PUBLIC_ROUTES[path];
    return {
      ...DEFAULT_META,
      ...entry,
      canonicalUrl: buildCanonicalUrl(entry.canonicalPath ?? path),
    };
  }

  if (ALIAS_OR_NOINDEX_STATIC[path]) {
    const entry = ALIAS_OR_NOINDEX_STATIC[path];
    return {
      ...DEFAULT_META,
      ...entry,
      canonicalUrl:
        entry.canonicalPath === null
          ? null
          : buildCanonicalUrl(entry.canonicalPath ?? path),
    };
  }

  if (NOINDEX_PREFIXES.some((prefix) => path === prefix || path.startsWith(prefix))) {
    return {
      ...DEFAULT_META,
      title: "Between Workspace",
      description: "Authenticated workspace and account area on Between.",
      robots: "noindex, nofollow",
      canonicalUrl: null,
    };
  }

  // Dynamic public job detail (/jobs/:jobId) and company detail (/jobs/companies/:companyId)
  if (/^\/jobs\/companies\/[^/]+$/.test(path)) {
    return {
      ...DEFAULT_META,
      title: "Company Profile & Open Roles | Between",
      description:
        "View company profile details, team culture, and active engineering openings on Between.",
      robots: "index, follow",
      canonicalUrl: buildCanonicalUrl(path),
    };
  }

  if (/^\/jobs\/[^/]+$/.test(path)) {
    return {
      ...DEFAULT_META,
      title: "Job Opening Details | Between Jobs",
      description:
        "Inspect required skills, role overview, and apply directly with an ATS-ready resume on Between.",
      robots: "index, follow",
      canonicalUrl: buildCanonicalUrl(path),
    };
  }

  // Unknown route -> 404 page
  return {
    ...DEFAULT_META,
    title: "Page Not Found (404) | Between",
    description: "The requested page could not be found on Between.",
    robots: "noindex, nofollow",
    canonicalUrl: null,
  };
}

function upsertMeta(attrName, attrValue, content) {
  if (typeof document === "undefined") return;
  const selector = `meta[${attrName}="${attrValue}"]`;
  const existing = document.head.querySelectorAll(selector);
  if (!content) {
    existing.forEach((node) => node.remove());
    return;
  }
  let el = existing[0];
  if (!el) {
    el = document.createElement("meta");
    el.setAttribute(attrName, attrValue);
    document.head.appendChild(el);
  }
  el.setAttribute("content", content);
  for (let i = 1; i < existing.length; i += 1) {
    existing[i].remove();
  }
}

function upsertCanonical(canonicalUrl) {
  if (typeof document === "undefined") return;
  const existing = document.head.querySelectorAll('link[rel="canonical"]');
  if (!canonicalUrl) {
    existing.forEach((node) => node.remove());
    return;
  }
  let link = existing[0];
  if (!link) {
    link = document.createElement("link");
    link.setAttribute("rel", "canonical");
    document.head.appendChild(link);
  }
  link.setAttribute("href", canonicalUrl);
  for (let i = 1; i < existing.length; i += 1) {
    existing[i].remove();
  }
}

function upsertJsonLd(jsonLd) {
  if (typeof document === "undefined") return;
  const existing = document.getElementById("seo-jsonld");
  if (!jsonLd) {
    if (existing) existing.remove();
    return;
  }
  const script = existing || document.createElement("script");
  script.id = "seo-jsonld";
  script.type = "application/ld+json";
  script.textContent = JSON.stringify(jsonLd);
  if (!existing) {
    document.head.appendChild(script);
  }
}

export function syncDocumentHead(seo = {}) {
  if (typeof document === "undefined") return;
  const merged = {
    ...DEFAULT_META,
    ...seo,
  };
  const resolvedCanonical =
    merged.canonicalUrl !== undefined
      ? merged.canonicalUrl
      : merged.canonicalPath === null
        ? null
        : merged.canonicalPath
          ? buildCanonicalUrl(merged.canonicalPath)
          : buildCanonicalUrl(window.location?.pathname || "/");

  document.title = merged.title;

  upsertMeta("name", "description", merged.description);
  upsertMeta("name", "keywords", merged.keywords);
  upsertMeta("name", "robots", merged.robots);
  upsertCanonical(resolvedCanonical);

  const ogUrl = resolvedCanonical || `${SITE_URL}${normalizePathname(window.location?.pathname || "/")}`;
  upsertMeta("property", "og:type", merged.ogType || "website");
  upsertMeta("property", "og:site_name", SITE_NAME);
  upsertMeta("property", "og:url", ogUrl);
  upsertMeta("property", "og:title", merged.title);
  upsertMeta("property", "og:description", merged.description);
  upsertMeta("property", "og:image", merged.ogImage || DEFAULT_OG_IMAGE);
  upsertMeta("property", "og:image:alt", merged.ogImageAlt || DEFAULT_OG_IMAGE_ALT);

  // Clean up any legacy property="twitter:*" tags before syncing name="twitter:*"
  document.head
    .querySelectorAll('meta[property^="twitter:"]')
    .forEach((node) => node.remove());

  upsertMeta("name", "twitter:card", "summary_large_image");
  upsertMeta("name", "twitter:title", merged.title);
  upsertMeta("name", "twitter:description", merged.description);
  upsertMeta("name", "twitter:image", merged.ogImage || DEFAULT_OG_IMAGE);
  upsertMeta("name", "twitter:image:alt", merged.ogImageAlt || DEFAULT_OG_IMAGE_ALT);

  upsertJsonLd(merged.jsonLd);
}

function escapeHtmlAttr(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function escapeHtmlText(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

export function injectSeoAndAppIntoHtml(templateHtml, seo, appHtml = "") {
  const merged = {
    ...DEFAULT_META,
    ...seo,
  };
  const canonicalUrl = merged.canonicalUrl ?? buildCanonicalUrl(merged.canonicalPath || "/");
  const ogUrl = canonicalUrl || `${SITE_URL}/`;

  const headTags = [
    `<title>${escapeHtmlText(merged.title)}</title>`,
    `<meta name="description" content="${escapeHtmlAttr(merged.description)}" />`,
    merged.keywords
      ? `<meta name="keywords" content="${escapeHtmlAttr(merged.keywords)}" />`
      : "",
    `<meta name="author" content="Between" />`,
    `<meta name="robots" content="${escapeHtmlAttr(merged.robots || "index, follow")}" />`,
    canonicalUrl
      ? `<link rel="canonical" href="${escapeHtmlAttr(canonicalUrl)}" />`
      : "",
    `<meta property="og:type" content="${escapeHtmlAttr(merged.ogType || "website")}" />`,
    `<meta property="og:site_name" content="${SITE_NAME}" />`,
    `<meta property="og:url" content="${escapeHtmlAttr(ogUrl)}" />`,
    `<meta property="og:title" content="${escapeHtmlAttr(merged.title)}" />`,
    `<meta property="og:description" content="${escapeHtmlAttr(merged.description)}" />`,
    `<meta property="og:image" content="${escapeHtmlAttr(merged.ogImage || DEFAULT_OG_IMAGE)}" />`,
    `<meta property="og:image:alt" content="${escapeHtmlAttr(merged.ogImageAlt || DEFAULT_OG_IMAGE_ALT)}" />`,
    `<meta name="twitter:card" content="summary_large_image" />`,
    `<meta name="twitter:title" content="${escapeHtmlAttr(merged.title)}" />`,
    `<meta name="twitter:description" content="${escapeHtmlAttr(merged.description)}" />`,
    `<meta name="twitter:image" content="${escapeHtmlAttr(merged.ogImage || DEFAULT_OG_IMAGE)}" />`,
    `<meta name="twitter:image:alt" content="${escapeHtmlAttr(merged.ogImageAlt || DEFAULT_OG_IMAGE_ALT)}" />`,
    merged.jsonLd
      ? `<script id="seo-jsonld" type="application/ld+json">${JSON.stringify(merged.jsonLd).replace(/<\/script>/gi, "<\\/script>")}</script>`
      : "",
  ]
    .filter(Boolean)
    .join("\n    ");

  let output = templateHtml
    .replace(/<title>[\s\S]*?<\/title>/gi, "")
    .replace(/<meta\s+name="(?:description|keywords|author|robots|twitter:[^"]*)"[^>]*\/?>/gi, "")
    .replace(/<meta\s+property="(?:og:[^"]*|twitter:[^"]*)"[^>]*\/?>/gi, "")
    .replace(/<link\s+rel="canonical"[^>]*\/?>/gi, "")
    .replace(/<script[^>]*id="seo-jsonld"[^>]*>[\s\S]*?<\/script>/gi, "")
    .replace(/<!--\s*(?:Open Graph \/ Facebook|Twitter)\s*-->/gi, "")
    .replace(/\n\s*\n\s*(?=<\/head>)/g, "\n");

  output = output.replace("</head>", `    ${headTags}\n  </head>`);
  output = output.replace('<div id="root"></div>', `<div id="root">${appHtml}</div>`);
  return output;
}
