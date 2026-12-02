"use client";

import { type SetStateAction, useDeferredValue, useEffect, useMemo, useState } from "react";
import { moduleAuthors, moduleHasAuthor, searchModules } from "@/lib/module-search";
import { normalizeSearchText } from "@/lib/format";
import { countModulesByStatus, moduleMatchesStatus, normalizedModuleOrigin } from "@/lib/modules";
import type { ModuleInfo } from "@/lib/types";

export const MODULES_PER_PAGE = 50;

/** Liste paginée, ou modules regroupés par dépôt d'origine. */
export type ModuleView = "list" | "repository";
const MODULE_VIEW_STORAGE_KEY = "sdk-local-manager.modules-view";
const MODULE_FILTERS_STORAGE_KEY = "sdk-local-manager.module-filters";
const MODULE_PAGES_STORAGE_KEY = "sdk-local-manager.module-pages";
type Filters = { search: string; status: string; origin: string; author: string };
const DEFAULT_FILTERS: Filters = { search: "", status: "all", origin: "all", author: "all" };

function storedFilters(): Record<string, Filters> {
  try {
    const value: unknown = JSON.parse(window.sessionStorage.getItem(MODULE_FILTERS_STORAGE_KEY) || "{}");
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    return Object.fromEntries(
      Object.entries(value).filter(
        (entry): entry is [string, Filters] =>
          !!entry[1] &&
          typeof entry[1] === "object" &&
          ["search", "status", "origin", "author"].every(
            (key) => typeof (entry[1] as Record<string, unknown>)[key] === "string",
          ),
      ),
    );
  } catch {
    return {};
  }
}

function storedModuleView(): ModuleView {
  if (typeof window === "undefined") return "repository";
  try {
    return window.localStorage.getItem(MODULE_VIEW_STORAGE_KEY) === "list" ? "list" : "repository";
  } catch {
    return "repository";
  }
}

/** Recherche, filtres d'état et d'origine, pagination et vue (liste ou par dépôt) des modules d'un projet. */
export function useModuleFilters(
  modules: ModuleInfo[],
  projectName: string | undefined,
  database: string,
  workspace: string,
  modulesReady: boolean,
) {
  const [filtersByProject, setFiltersByProject] = useState(storedFilters);
  const projectKey = JSON.stringify([workspace, projectName || ""]);
  const { search, status, origin, author } = filtersByProject[projectKey] || DEFAULT_FILTERS;
  const pageKey = JSON.stringify([workspace, projectName || "", database]);
  const [pages, setPages] = useState<Record<string, number>>(() => {
    try {
      const value: unknown = JSON.parse(window.sessionStorage.getItem(MODULE_PAGES_STORAGE_KEY) || "{}");
      if (!value || typeof value !== "object" || Array.isArray(value)) return {};
      return Object.fromEntries(
        Object.entries(value).filter(([, page]) => Number.isSafeInteger(page) && (page as number) > 0),
      );
    } catch {
      return {};
    }
  });
  const page = pages[pageKey] || 1;
  function setPage(update: SetStateAction<number>) {
    setPages((current) => {
      const previous = current[pageKey] || 1;
      const nextPage = typeof update === "function" ? update(previous) : update;
      const next = { ...current, [pageKey]: nextPage };
      try {
        window.sessionStorage.setItem(MODULE_PAGES_STORAGE_KEY, JSON.stringify(next));
      } catch {
        /* Mémoire de la fenêtre. */
      }
      return next;
    });
  }
  function updateFilters(changes: Partial<Filters>) {
    setFiltersByProject((current) => {
      const next = { ...current, [projectKey]: { ...(current[projectKey] || DEFAULT_FILTERS), ...changes } };
      try {
        window.sessionStorage.setItem(MODULE_FILTERS_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Les filtres restent disponibles tant que l'onglet est ouvert.
      }
      return next;
    });
    setPage(1);
  }
  const setSearch = (search: string) => updateFilters({ search });
  const setStatus = (status: string) => updateFilters({ status });
  const setOrigin = (origin: string) => updateFilters({ origin });
  const setAuthor = (author: string) => updateFilters({ author });
  const [view, setViewState] = useState<ModuleView>(storedModuleView);

  function setView(next: ModuleView) {
    setViewState(next);
    try {
      window.localStorage.setItem(MODULE_VIEW_STORAGE_KEY, next);
    } catch {
      // Préférence de confort : sans stockage, la vue choisie vaut jusqu'à la fermeture.
    }
  }

  const deferredSearch = useDeferredValue(search);
  const authors = useMemo(() => {
    const names = new Map<string, string>();
    for (const item of modules) {
      for (const name of moduleAuthors(item.author)) {
        const key = normalizeSearchText(name);
        if (key && !names.has(key)) names.set(key, name);
      }
    }
    return Array.from(names, ([value, label]) => ({ value: `author:${value}`, label })).sort((a, b) =>
      a.label.localeCompare(b.label, "fr"),
    );
  }, [modules]);
  // Recherche, origine et auteur d'abord : les pastilles d'état comptent sur ce résultat,
  // pour dire combien de modules chaque état afficherait.
  const matching = useMemo(() => {
    // Le titre affiché (« Ventes ») compte autant que le nom technique (sale_management), et les
    // résultats arrivent du plus pertinent au moins pertinent : l'application d'abord.
    return searchModules(modules, deferredSearch)
      .filter(
        (module) =>
          origin === "all" || normalizedModuleOrigin(module.origin, module.source_path || module.path) === origin,
      )
      .filter((module) => author === "all" || moduleHasAuthor(module.author, author.slice("author:".length)));
  }, [deferredSearch, modules, origin, author]);
  const statusCounts = useMemo(() => countModulesByStatus(matching), [matching]);
  const filtered = useMemo(
    () => matching.filter((module) => moduleMatchesStatus(module.state, status)),
    [matching, status],
  );

  const pageCount = Math.max(1, Math.ceil(filtered.length / MODULES_PER_PAGE));
  const visible = useMemo(() => {
    const start = (page - 1) * MODULES_PER_PAGE;
    return filtered.slice(start, start + MODULES_PER_PAGE);
  }, [filtered, page]);

  useEffect(() => {
    if (modulesReady && deferredSearch === search && page > pageCount) setPage(pageCount);
  }, [modulesReady, deferredSearch, search, page, pageCount, pageKey]);

  const active = search !== "" || status !== "all" || origin !== "all" || author !== "all";
  function reset() {
    updateFilters(DEFAULT_FILTERS);
  }

  return {
    search,
    setSearch,
    status,
    setStatus,
    statusCounts,
    origin,
    setOrigin,
    author,
    setAuthor,
    authors,
    page,
    setPage,
    pageCount,
    view,
    setView,
    filtered,
    visible,
    active,
    reset,
  };
}

export type ModuleFilters = ReturnType<typeof useModuleFilters>;
