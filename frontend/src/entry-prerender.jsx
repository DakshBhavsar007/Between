import React from "react";
import { renderToString } from "react-dom/server";
import { StaticRouter } from "react-router-dom";
import { AppShell } from "./App";
import { resolveRouteSeo } from "./seo/routeMeta";

export function renderRoute(url) {
  const appHtml = renderToString(
    <React.StrictMode>
      <AppShell routerComponent={StaticRouter} routerProps={{ location: url }} />
    </React.StrictMode>
  );
  const seo = resolveRouteSeo(url);
  return { appHtml, seo };
}
