import type { Metadata } from "next";
import { query } from "@/lib/db";
import { getCurrentUser } from "@/lib/auth";
import { providerUsageHealth, readProviderUsage } from "@/lib/provider-quota";
import { SiteHeader } from "@/components/SiteHeader";
import { SiteFooter } from "@/components/SiteFooter";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Статус API — Kino API", description: "Текущее состояние Kino API и каталога.", alternates: { canonical: "/status" } };

async function checkDatabase(): Promise<number> {
  const start = performance.now();
  await query("SELECT 1");
  return Math.max(1, Math.round(performance.now() - start));
}

export default async function Page() {
  let healthy = true;
  let latency = 0;
  let authenticated = false;
  let providerHealth: "ok" | "degraded" | "exhausted" = "ok";

  try {
    const userPromise = getCurrentUser().catch(() => null);
    latency = await checkDatabase();
    const user = await userPromise;
    authenticated = Boolean(user);
  } catch {
    healthy = false;
  }

  try {
    providerHealth = providerUsageHealth(await readProviderUsage());
  } catch {
    providerHealth = "ok";
  }

  return (
    <div className="marketing-page">
      <SiteHeader authenticated={authenticated} />
      <main className="simple-page status-page">
        <div className="simple-hero">
          <span>СТАТУС СИСТЕМЫ</span>
          <h1>{healthy ? "Все системы работают" : "Наблюдаем неполадки"}</h1>
          <p>Актуальное состояние публичного API и подключённых компонентов.</p>
        </div>
        <div className="status-summary">
          <i className={healthy ? "healthy" : "down"} />
          <div>
            <strong>{healthy ? "API доступен" : "API временно недоступен"}</strong>
            <span>Последняя проверка только что · {latency} мс</span>
          </div>
        </div>
        <div className="status-services">
          <div><span>Публичный API</span><b>{healthy ? "Работает" : "Ошибка"}</b></div>
          <div><span>Документация</span><b>Работает</b></div>
          <div><span>Авторизация</span><b>{healthy ? "Работает" : "Ошибка"}</b></div>
          <div>
            <span>Источники таймингов</span>
            <b>{providerHealth === "ok" ? "Работает" : providerHealth === "degraded" ? "Ограничения" : "Лимит исчерпан"}</b>
          </div>
        </div>
      </main>
      <SiteFooter />
    </div>
  );
}

