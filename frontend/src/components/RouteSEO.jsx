import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { resolveRouteSeo, syncDocumentHead } from "../seo/routeMeta";

/**
 * Keeps document title, canonical URL, robots directive, Open Graph,
 * Twitter cards, and default structured data in sync on every route change.
 */
export default function RouteSEO() {
  const { pathname } = useLocation();

  useEffect(() => {
    const seo = resolveRouteSeo(pathname);
    syncDocumentHead(seo);
  }, [pathname]);

  return null;
}
