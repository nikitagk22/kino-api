"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowLeft, ArrowSquareOut, BookOpenText, CaretDown, Check, Clipboard, Code, Database,
  DownloadSimple, House, Key, List, MagnifyingGlass, PaperPlaneTilt, SidebarSimple, X,
} from "@phosphor-icons/react";
import { categories, endpoints, type ApiEndpoint } from "@/lib/api-catalog";
import { copyText } from "@/lib/copy-text";

type Language = "curl" | "javascript" | "python";

function requestCode(endpoint: ApiEndpoint, language: Language, token: string, base: string) {
  const fullUrlStr = `${base}${endpoint.examplePath}`;
  const auth = token || "YOUR_API_KEY";
  const [basePath, queryString] = fullUrlStr.split("?");
  const queryParams = queryString ? Array.from(new URLSearchParams(queryString).entries()) : [];
  const safeUrl = fullUrlStr.replace(/[\u0400-\u04FF]/g, (char) => encodeURIComponent(char));

  if (endpoint.method === "POST") {
    const body = JSON.stringify(endpoint.body ?? {}, null, 2);
    if (language === "javascript") return `const response = await fetch("${safeUrl}", {\n  method: "POST",\n  headers: {\n    Authorization: "Bearer ${auth}",\n    "Content-Type": "application/json"\n  },\n  body: JSON.stringify(${body})\n});\n\nconst data = await response.json();`;
    if (language === "python") return `import requests\n\nresponse = requests.post(\n    "${safeUrl}",\n    headers={"Authorization": "Bearer ${auth}"},\n    json=${body}\n)\n\ndata = response.json()`;
    return `curl --request POST \\\n  --url '${safeUrl}' \\\n  --header 'Authorization: Bearer ${auth}' \\\n  --header 'Content-Type: application/json' \\\n  --data '${JSON.stringify(endpoint.body ?? {})}'`;
  }

  if (language === "javascript") {
    if (!queryParams.length) {
      return `const response = await fetch("${basePath}", {\n  headers: {\n    Authorization: "Bearer ${auth}",\n    Accept: "application/json"\n  }\n});\n\nconst data = await response.json();`;
    }
    const paramsJs = queryParams.map(([k, v]) => `url.searchParams.append("${k}", "${v}");`).join("\n");
    return `const url = new URL("${basePath}");\n${paramsJs}\n\nconst response = await fetch(url, {\n  headers: {\n    Authorization: "Bearer ${auth}",\n    Accept: "application/json"\n  }\n});\n\nconst data = await response.json();`;
  }

  if (language === "python") {
    if (!queryParams.length) {
      return `import requests\n\nresponse = requests.get(\n    "${basePath}",\n    headers={"Authorization": "Bearer ${auth}"}\n)\n\ndata = response.json()`;
    }
    const paramsObj = Object.fromEntries(queryParams);
    const paramsPy = JSON.stringify(paramsObj, null, 4).replace(/\n/g, "\n    ");
    return `import requests\n\nparams = ${paramsPy}\nheaders = {"Authorization": "Bearer ${auth}"}\n\nresponse = requests.get("${basePath}", headers=headers, params=params)\ndata = response.json()`;
  }

  if (queryParams.some(([, v]) => /[\u0400-\u04FF]/.test(v))) {
    const dataArgs = queryParams.map(([k, v]) => `  --data-urlencode '${k}=${v}'`).join(" \\\n");
    return `curl -s -G \\\n  --url '${basePath}' \\\n${dataArgs} \\\n  --header 'Accept: application/json' \\\n  --header 'Authorization: Bearer ${auth}'`;
  }

  return `curl --request GET \\\n  --url '${safeUrl}' \\\n  --header 'Accept: application/json' \\\n  --header 'Authorization: Bearer ${auth}'`;
}

function SyntaxJson({ value }: { value: unknown }) {
  const serialized = JSON.stringify(value, null, 2);
  return <pre className="code-output">{serialized}</pre>;
}

function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button className="icon-button" aria-label="Скопировать" onClick={async () => { if (await copyText(value)) { setCopied(true); window.setTimeout(() => setCopied(false), 1400); } }}>
      {copied ? <Check size={17} /> : <Clipboard size={17} />}
    </button>
  );
}

export function DocsPortal({ baseUrl }: { baseUrl: string }) {
  const [activeBaseUrl] = useState(() =>
    typeof window !== "undefined" && window.location.origin ? window.location.origin : baseUrl,
  );
  const [selectedId, setSelectedId] = useState("overview");
  const [search, setSearch] = useState("");
  const [collapsedCategories, setCollapsedCategories] = useState<Record<string, boolean>>({});
  const [language, setLanguage] = useState<Language>("curl");
  const [token, setToken] = useState("");
  const [response, setResponse] = useState<unknown>(endpoints[0].response);
  const [status, setStatus] = useState<number | null>(200);
  const [loading, setLoading] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const sidebarRef = useRef<HTMLElement | null>(null);
  const navRef = useRef<HTMLElement | null>(null);
  const isHoveringSidebar = useRef(false);
  const lastSidebarScrollTime = useRef(0);
  const isProgrammaticScroll = useRef(false);
  const programmaticScrollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const endpoint = endpoints.find((item) => item.id === selectedId) ?? endpoints[0];
  const isOverview = selectedId === "overview";
  const code = requestCode(endpoint, language, token, activeBaseUrl);
  const visibleEndpoints = useMemo(() => endpoints.filter((item) => `${item.title} ${item.path}`.toLowerCase().includes(search.toLowerCase())), [search]);

  useEffect(() => {
    let frame = 0;
    try {
      const saved = window.localStorage.getItem("kino-docs-collapsed-categories");
      if (saved) {
        const parsed = JSON.parse(saved) as Record<string, boolean>;
        frame = window.requestAnimationFrame(() => setCollapsedCategories(parsed));
      }
    } catch {
      // Ignore unavailable or malformed local storage.
    }
    return () => window.cancelAnimationFrame(frame);
  }, []);

  useEffect(() => {
    window.localStorage.setItem("kino-docs-collapsed-categories", JSON.stringify(collapsedCategories));
  }, [collapsedCategories]);

  // Isolate sidebar scrolling and prevent scroll chaining to document
  useEffect(() => {
    const sidebar = sidebarRef.current;
    const nav = navRef.current;
    if (!sidebar || !nav) return;

    const handleWheel = (e: WheelEvent) => {
      lastSidebarScrollTime.current = Date.now();

      const isInsideNav = nav.contains(e.target as Node);
      if (!isInsideNav) {
        const canScrollDown = nav.scrollTop + nav.clientHeight < nav.scrollHeight - 1;
        const canScrollUp = nav.scrollTop > 0;
        if ((e.deltaY > 0 && canScrollDown) || (e.deltaY < 0 && canScrollUp)) {
          nav.scrollTop += e.deltaY;
        }
        e.preventDefault();
        return;
      }

      const isAtTop = nav.scrollTop <= 0;
      const isAtBottom = nav.scrollTop + nav.clientHeight >= nav.scrollHeight - 1;

      if ((isAtTop && e.deltaY < 0) || (isAtBottom && e.deltaY > 0)) {
        e.preventDefault();
      }
    };

    sidebar.addEventListener("wheel", handleWheel, { passive: false });
    return () => sidebar.removeEventListener("wheel", handleWheel);
  }, []);

  useEffect(() => {
    const nav = navRef.current;
    if (!nav) return;

    // Do NOT auto-scroll sidebar if user is hovering over it or actively scrolling it
    if (isHoveringSidebar.current || Date.now() - lastSidebarScrollTime.current < 1200) {
      return;
    }

    if (selectedId === "overview") {
      nav.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }

    const frame = window.requestAnimationFrame(() => {
      const activeBtn = nav.querySelector<HTMLButtonElement>(".nav-items > button.active");
      if (!activeBtn) return;

      const navRect = nav.getBoundingClientRect();
      const btnRect = activeBtn.getBoundingClientRect();

      const isAbove = btnRect.top < navRect.top + 36;
      const isBelow = btnRect.bottom > navRect.bottom - 36;

      if (isAbove) {
        nav.scrollBy({ top: btnRect.top - navRect.top - 48, behavior: "smooth" });
      } else if (isBelow) {
        nav.scrollBy({ top: btnRect.bottom - navRect.bottom + 48, behavior: "smooth" });
      }
    });

    return () => window.cancelAnimationFrame(frame);
  }, [selectedId, collapsedCategories]);

  useEffect(() => {
    const observer = new IntersectionObserver(
      (entries) => {
        if (isProgrammaticScroll.current) return;

        const visible = entries.filter((e) => e.isIntersecting);
        if (visible.length > 0) {
          const topEntry = visible.reduce((prev, curr) =>
            Math.abs(curr.boundingClientRect.top) < Math.abs(prev.boundingClientRect.top) ? curr : prev
          );
          if (topEntry.target.id) {
            const targetId = topEntry.target.id;
            setSelectedId(targetId);
            const foundEndpoint = endpoints.find((item) => item.id === targetId);
            if (foundEndpoint) {
              setCollapsedCategories((current) => ({ ...current, [foundEndpoint.category]: false }));
              setResponse(foundEndpoint.response);
            }
          }
        }
      },
      { rootMargin: "-10% 0px -55% 0px", threshold: [0, 0.25, 0.5, 0.75, 1.0] }
    );

    const sections = document.querySelectorAll(".docs-endpoint-section");
    sections.forEach((s) => observer.observe(s));

    return () => {
      observer.disconnect();
      if (programmaticScrollTimer.current) {
        clearTimeout(programmaticScrollTimer.current);
      }
    };
  }, []);

  async function testRequest() {
    setLoading(true);
    setResponse(null);
    try {
      const result = await fetch(endpoint.examplePath, {
        method: endpoint.method,
        headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(endpoint.body ? { "Content-Type": "application/json" } : {}) },
        body: endpoint.body ? JSON.stringify(endpoint.body) : undefined,
      });
      setStatus(result.status);
      setResponse(await result.json());
    } catch (cause) {
      setStatus(0);
      setResponse({ error: { message: cause instanceof Error ? cause.message : "Request failed" } });
    } finally {
      setLoading(false);
    }
  }

  function choose(id: string) {
    const selected = endpoints.find((item) => item.id === id);
    if (selected) setCollapsedCategories((current) => ({ ...current, [selected.category]: false }));
    setSelectedId(id);
    setResponse(selected?.response ?? null);
    setStatus(200);
    setMobileOpen(false);

    isProgrammaticScroll.current = true;
    if (programmaticScrollTimer.current) {
      clearTimeout(programmaticScrollTimer.current);
    }
    programmaticScrollTimer.current = setTimeout(() => {
      isProgrammaticScroll.current = false;
    }, 900);

    if (id === "overview") {
      window.scrollTo({ top: 0, behavior: "smooth" });
    } else {
      const targetElement = document.getElementById(id);
      if (targetElement) {
        targetElement.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  }

  function toggleCategory(category: string) {
    setCollapsedCategories((current) => ({ ...current, [category]: !current[category] }));
  }

  return (
    <main className="portal-shell">
      <header className="mobile-header">
        <button className="icon-button" onClick={() => setMobileOpen(true)} aria-label="Открыть меню"><List size={21} /></button>
        <Link href="/" className="brand-mark" title="На главную"><Database size={18} weight="fill" /> Kino API</Link>
        <div className="mobile-header-actions">
          <Link href="/" className="icon-button" aria-label="На главную" title="На главную"><House size={18} /></Link>
          <a className="icon-button" href="/openapi.json" aria-label="OpenAPI"><ArrowSquareOut size={18} /></a>
        </div>
      </header>

      <aside
        ref={sidebarRef}
        className={`docs-sidebar ${mobileOpen ? "is-open" : ""}`}
        onMouseEnter={() => { isHoveringSidebar.current = true; }}
        onMouseLeave={() => { isHoveringSidebar.current = false; }}
      >
        <div className="sidebar-brand-row">
          <Link href="/" className="sidebar-brand" title="На главную">
            <span className="brand-icon"><Database size={20} weight="fill" /></span>
            <div><strong>Kino API</strong><span>Developer portal</span></div>
          </Link>
          <Link href="/" className="icon-button back-home-button" aria-label="На главную" title="На главную">
            <ArrowLeft size={17} />
          </Link>
          <button className="icon-button mobile-close" onClick={() => setMobileOpen(false)} aria-label="Закрыть"><X size={18} /></button>
        </div>
        <label className="search-box">
          <MagnifyingGlass size={18} />
          <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Поиск по API" aria-label="Поиск" />
          <kbd>⌘ K</kbd>
        </label>
        <nav
          ref={navRef}
          className="sidebar-nav"
          aria-label="Методы API"
          onScroll={() => { lastSidebarScrollTime.current = Date.now(); }}
        >
          <Link href="/" className="intro-link exit-link" title="Вернуться на главную">
            <ArrowLeft size={16} /> На главную
          </Link>
          <button
            className={`intro-link ${isOverview ? "active" : ""}`}
            onClick={() => choose("overview")}
          >
            <BookOpenText size={17} /> Введение
          </button>
          {categories.map((category) => {
            const children = visibleEndpoints.filter((item) => item.category === category);
            if (!children.length) return null;
            const collapsed = Boolean(collapsedCategories[category]);
            const groupId = `docs-category-${category.toLowerCase().replace(/[^a-zа-яё0-9]+/gi, "-")}`;
            return <section className="nav-group" key={category}>
              <button className={`nav-heading${collapsed ? " is-collapsed" : ""}`} onClick={() => toggleCategory(category)} aria-expanded={!collapsed} aria-controls={groupId}>
                <span>{category}</span><CaretDown size={15} aria-hidden="true" />
              </button>
              <div id={groupId} className={`nav-items${collapsed ? " is-collapsed" : ""}`} hidden={collapsed}>
              {children.map((item) => <button key={item.id} onClick={() => choose(item.id)} className={item.id === selectedId ? "active" : ""}>
                <span>{item.title}</span><code>{item.method}</code>
              </button>)}
              </div>
            </section>;
          })}
        </nav>
        <div className="sidebar-footer"><span className="status-dot" /> API v1 · OpenAPI 3.1</div>
      </aside>
      {mobileOpen && <button className="mobile-scrim" aria-label="Закрыть меню" onClick={() => setMobileOpen(false)} />}

      <article className="docs-content">
        <section id="overview" className="docs-endpoint-section">
          <div className="content-kicker"><span className="method-pill">API</span><code>v1 · JSON · OpenAPI 3.1</code></div>
          <h1>Начало работы</h1>
          <p className="lead">Kino API предоставляет единый каталог фильмов, сериалов, аниме, персон, сезонов, эпизодов и таймингов пропуска.</p>
          <div className="documentation-block">
            <h2>Публичный дамп каталога</h2>
            <p className="docs-note">Раз в две недели публикуется полный дамп каталога для локального запуска. Скачать: <a href="/downloads/catalog/latest.sql.gz">latest.sql.gz</a>, метаданные и sha256: <a href="/downloads/catalog/manifest.json">manifest.json</a>. JSON-обновления каталога два раза в день: <a href="/downloads/catalog/updates/manifest.json">updates/manifest.json</a>.</p>
          </div>
          <div className="documentation-block">
            <h2>Базовый адрес и версия</h2>
            <p className="docs-note">Публичные методы начинаются с <code>/api/v1</code>. Версия закреплена в URL; несовместимые изменения публикуются под новым префиксом. Ответы используют JSON и UTF-8. Доступность приложения проверяется инфраструктурой по <code>/openapi.json</code>, отдельного публичного health endpoint нет.</p>
          </div>
          <div className="documentation-block">
            <h2>Авторизация</h2>
            <p className="docs-note">Создайте ключ в личном кабинете и передавайте его как <code>Authorization: Bearer YOUR_API_KEY</code> либо <code>X-API-Key: YOUR_API_KEY</code>. Полный ключ показывается один раз.</p>
          </div>
          <div className="documentation-block">
            <h2>Лимиты и ошибки</h2>
            <p className="docs-note">Лимит — <code>8 запросов в секунду</code> на IP-адрес, есть кратковременный burst. API-ключ используется только для авторизации и не делит квоту между клиентами. После <code>429</code> ждите время из <code>Retry-After</code>. Ошибка содержит объект <code>error</code> с полями <code>code</code> и <code>message</code>. Для диагностики сохраняйте <code>X-Request-Id</code>.</p>
          </div>
          <div className="documentation-block">
            <h2>Идентификаторы и пагинация</h2>
            <p className="docs-note">Предпочтительный resolver — <code>/titles/by/{"{source}"}/{"{id}"}</code>. Для TMDB обязательно укажите <code>?type=movie</code> или <code>?type=tv</code>. Списки используют <code>page</code>/<code>limit</code>, а лента изменений — непрозрачный <code>cursor</code>.</p>
          </div>
          <div className="documentation-block">
            <h2>Локализация</h2>
            <p className="docs-note">Язык карточки выбирается заголовком <code>Accept-Language</code> (<code>ru</code>/<code>en</code>, регион и q-веса) или параметром <code>lang</code>. Без заголовка возвращается двуязычный ответ; с заголовком — одна языковая ветка и объект <code>language</code> с фактическим языком полей и признаком <code>fallback</code> для <code>title</code>/<code>description</code>/<code>tagline</code>. Пустые <code>tagline</code>, <code>trailers</code> и <code>description.short</code> не включаются. Жанры и страны локализуются для <code>en</code>; страны нормализуются по ISO 3166-1 для <code>ru</code>. Ответы содержат <code>Vary: Accept-Language</code>.</p>
          </div>
          <div className="documentation-block">
            <h2>Кодирование URL и кириллица</h2>
            <p className="docs-note">Запросы с кириллицей в URL должны быть URL-encoded (например, <code>?q=%D0%9C%D0%B0%D1%82%D1%80%D0%B8%D1%86%D0%B0</code>). В <code>curl</code> кодируйте параметры через <code>--data-urlencode &apos;q=Матрица&apos; -G</code>. Некодированные UTF-8 символы отклоняются с ошибкой <code>HTTP 400 Bad Request</code>.</p>
          </div>
          <div className="documentation-block">
            <h2>Источники рейтингов</h2>
            <p className="docs-note">В объекте <code>ratings</code> возвращаются данные TMDB, Kinopoisk, IMDb, Shikimori, MyAnimeList, а также массив <code>ratings.omdb</code> с внешними оценками критиков (например, <code>Rotten Tomatoes</code> и <code>Metacritic</code>).</p>
          </div>
        </section>

        {endpoints.map((item) => (
          <section id={item.id} key={item.id} className="docs-endpoint-section">
            <div className="content-kicker"><span className="method-pill">{item.method}</span><code>{item.path}</code></div>
            <h2>{item.title}</h2>
            <p className="lead">{item.description}</p>

            <div className="documentation-block">
              <h3>Запрос</h3>
              <div className="endpoint-line"><span>{item.method}</span><code>{item.path}</code></div>
            </div>

            {item.params?.length ? <div className="documentation-block">
              <h3>Параметры</h3>
              <div className="params-list">
                {item.params.map((param) => <div className="param-row" key={`${param.in}-${param.name}`}>
                  <div className="param-name"><code>{param.name}</code>{param.required && <span>required</span>}</div>
                  <div><div className="param-type">{param.type} · {param.in}</div><p>{param.description}</p>{param.example && <code className="param-example">пример: {param.example}</code>}</div>
                </div>)}
              </div>
            </div> : null}

            {item.body ? <div className="documentation-block"><h3>Тело запроса</h3><SyntaxJson value={item.body} /></div> : null}
          </section>
        ))}
      </article>

      <aside className="request-panel">
        <div className="auth-panel">
          <div className="panel-title"><span><Key size={17} /> Авторизация</span><small>Bearer</small></div>
          <input type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="Вставьте API-ключ" aria-label="API-ключ" />
        </div>

        <section className="code-panel">
          <header>
            <div className="language-tabs">
              {(["curl", "javascript", "python"] as const).map((item) => <button className={language === item ? "active" : ""} key={item} onClick={() => setLanguage(item)}>{item}</button>)}
            </div>
            <CopyButton value={code} />
          </header>
          <pre>{code}</pre>
          <button className="test-button" onClick={testRequest} disabled={loading}>
            {loading ? <span className="loading-bar" /> : <PaperPlaneTilt size={17} weight="fill" />}{loading ? "Выполняется" : "Выполнить запрос"}
          </button>
        </section>

        <section className="response-panel">
          <header><span>Ответ</span><div><span className={status && status >= 400 ? "status-bad" : "status-good"}>{status ?? "—"}</span><CopyButton value={JSON.stringify(response, null, 2)} /></div></header>
          {loading ? <div className="skeleton-response"><i /><i /><i /><i /></div> : response ? <SyntaxJson value={response} /> : <div className="empty-response"><Code size={24} /><span>Ответ появится здесь</span></div>}
        </section>

        <a className="openapi-link" href="/openapi.json" download><DownloadSimple size={18} /> Скачать OpenAPI 3.1</a>
      </aside>
    </main>
  );
}
