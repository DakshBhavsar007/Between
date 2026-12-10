import { useEffect } from "react";
import { buildCanonicalUrl, syncDocumentHead } from "../seo/routeMeta";

/**
 * Synchronizes page title, description, canonical URL, robots directive,
 * Open Graph tags, Twitter tags, and optional JSON-LD cleanly with zero duplicates.
 */
export default function useDocumentTitle(title, description, options = {}) {
  const {
    canonicalPath,
    canonicalUrl,
    robots,
    keywords,
    ogImage,
    ogImageAlt,
    ogType,
    jsonLd,
    rawTitle = false,
  } = options;

  const jsonLdSerialized = jsonLd ? JSON.stringify(jsonLd) : "";

  useEffect(() => {
    const formattedTitle = title
      ? rawTitle || title.includes("Between")
        ? title
        : `${title} | Between`
      : "Between — AI Resume Analyzer, Screening & ATS Recruiter Platform";

    const nextSeo = {
      title: formattedTitle,
    };

    if (description) nextSeo.description = description;
    if (keywords) nextSeo.keywords = keywords;
    if (robots) nextSeo.robots = robots;
    if (ogImage) nextSeo.ogImage = ogImage;
    if (ogImageAlt) nextSeo.ogImageAlt = ogImageAlt;
    if (ogType) nextSeo.ogType = ogType;
    if (canonicalUrl !== undefined) {
      nextSeo.canonicalUrl = canonicalUrl;
    } else if (canonicalPath !== undefined) {
      nextSeo.canonicalUrl = buildCanonicalUrl(canonicalPath);
    }
    if (jsonLdSerialized) {
      nextSeo.jsonLd = JSON.parse(jsonLdSerialized);
    }

    syncDocumentHead(nextSeo);
  }, [
    title,
    description,
    canonicalPath,
    canonicalUrl,
    robots,
    keywords,
    ogImage,
    ogImageAlt,
    ogType,
    jsonLdSerialized,
    rawTitle,
  ]);
}
