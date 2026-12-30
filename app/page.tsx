import type { Metadata } from "next";
import Link from "next/link";
import { ArrowRight, ArrowsClockwise, CheckCircle, FilmSlate, Gauge, Lightning, MagnifyingGlass, PlayCircle, Stack, Television, UsersThree } from "@phosphor-icons/react/dist/ssr";
import { query } from "@/lib/db";
import { getCurrentUser } from "@/lib/auth";
import { isTelegramAuthEnabled } from "@/lib/telegram-oidc";
import { SiteHeader } from "@/components/SiteHeader";
import { SiteFooter } from "@/components/SiteFooter";
import { HomeDemo } from "@/components/HomeDemo";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Kino API — API фильмов и сериалов", description: "API каталога фильмов, сериалов, сезонов, эпизодов, актёров, рейтингов и таймингов. Более миллиона тайтлов и понятная документация OpenAPI.", alternates: { canonical: "/" }, openGraph: { title: "Kino API — данные о кино для вашего продукта", description: "Более миллиона фильмов и сериалов через единый JSON API.", type: "website", locale: "ru_RU" } };

async function catalogStats() {
  try {
    const result = await query<{ movies: string; shows: string; episodes: string; people: string }>(
      `SELECT movies, shows, episodes, people FROM catalog_stats WHERE id`,
    );
    const row = result.rows[0];
    if (row) {
      return {
        movies: Number(row.movies),
        shows: Number(row.shows),
        episodes: Number(row.episodes),
        people: Number(row.people),
      };
    }
  } catch {
    // Keep the marketing page usable while the stats table is being created.
  }
  return { movies: 865029, shows: 154116, episodes: 6481814, people: 2371985 };
}

function compact(value: number) { return new Intl.NumberFormat("ru-RU", { notation: "compact", maximumFractionDigits: 1 }).format(value); }

export default async function Home() {
  const [stats, user] = await Promise.all([catalogStats(), getCurrentUser().catch(() => null)]);
  const telegramAuth = isTelegramAuthEnabled();
  const schema = { "@context": "https://schema.org", "@type": "WebAPI", name: "Kino API", description: "API фильмов, сериалов, персон, сезонов и эпизодов", documentation: `${process.env.PUBLIC_BASE_URL!}/docs`, provider: { "@type": "Organization", name: "Kino API" } };
  return <div className="marketing-page"><SiteHeader authenticated={Boolean(user)} /><main>
    <section className="hero-section"><div className="hero-grid-lines" /><div className="hero-copy"><div className="eyebrow"><span /> Единый API о кино</div><h1>Весь экранный мир.<br /><em>В одном запросе.</em></h1><p>Фильмы, сериалы, сезоны, эпизоды, актёры, рейтинги и тайминги — готовые данные для вашего приложения.</p><div className="hero-actions"><Link className="primary-action" href={user ? "/account" : telegramAuth ? "/auth/register" : "/auth/login"}>{user ? "Открыть кабинет" : telegramAuth ? "Получить API-ключ" : "Настроить доступ"}<ArrowRight size={17} /></Link><Link className="secondary-action" href="/docs">Открыть документацию</Link></div><div className="hero-proof"><span><CheckCircle size={15} weight="fill" /> OpenAPI 3.1</span><span><CheckCircle size={15} weight="fill" /> JSON</span><span><CheckCircle size={15} weight="fill" /> Быстрый старт</span></div></div><div className="hero-demo"><HomeDemo /></div></section>
    <section className="stats-strip" aria-label="Размер каталога"><div><strong>{compact(stats.movies)}</strong><span>фильмов</span></div><div><strong>{compact(stats.shows)}</strong><span>сериалов</span></div><div><strong>{compact(stats.episodes)}</strong><span>эпизодов</span></div><div><strong>{compact(stats.people)}</strong><span>персон</span></div></section>
    <section className="performance-section" id="performance"><div className="performance-copy"><span>ДЛЯ БОЛЬШИХ КАТАЛОГОВ</span><h2>Забирайте только то,<br />что изменилось</h2><p>Cursor-пагинация не замедляется на глубоких страницах, а пакетный endpoint сокращает десятки сетевых запросов до одного.</p><Link href="/docs">Открыть методы синхронизации <ArrowRight size={16} /></Link></div><div className="performance-terminal" aria-label="Пример cursor-синхронизации"><header><span><i /> incremental-sync</span><code>200 OK</code></header><div><code>GET /api/v1/changes?limit=500</code><p><span>nextCursor</span><b>eyJ1cGRhdGVkQXQiOi...</b></p><p><span>hasMore</span><b>true</b></p><p><span>count</span><b>500</b></p></div></div><div className="performance-facts"><article><Gauge size={21} /><strong>8 запросов/сек</strong><span>Лимит на IP с кратковременным burst: один ключ можно использовать в разных приложениях</span></article><article><Stack size={21} /><strong>50 карточек</strong><span>Одним пакетным POST с сохранением порядка</span></article><article><ArrowsClockwise size={21} /><strong>Cursor sync</strong><span>Без тяжёлого OFFSET на глубоких страницах</span></article></div></section>
    <section className="coverage-section" id="coverage"><div className="section-heading"><span>ПОКРЫТИЕ</span><h2>Не только название и постер</h2><p>Связанные сущности уже собраны в предсказуемую структуру — вам остаётся построить продукт.</p></div><div className="coverage-grid"><article className="coverage-lead"><FilmSlate size={28} /><h3>Карточки тайтлов</h3><p>Локализованные названия и описания, даты, жанры, страны, возрастные рейтинги, постеры, фоны и трейлеры.</p><div className="field-cloud"><span>title.ru</span><span>ratings.kp</span><span>images.poster</span><span>release.year</span><span>genres[]</span></div></article><article><Television size={24} /><h3>Сезоны и серии</h3><p>Полная структура сериалов с датами выхода, кадрами, длительностью и рейтингами эпизодов.</p></article><article><UsersThree size={24} /><h3>Актёры и режиссёры</h3><p>Персоны, роли, персонажи и фильмография.</p></article><article><PlayCircle size={24} /><h3>Тайминги</h3><p>Интро, рекап и финальные титры там, где данные доступны.</p></article><article><MagnifyingGlass size={24} /><h3>Поиск и внешние ID</h3><p>Поиск по названиям и запросы по TMDB, Kinopoisk, IMDb, Shikimori и MyAnimeList.</p></article></div></section>
    <section className="how-section"><div className="section-heading"><span>СТАРТ</span><h2>От входа до первого ответа</h2></div><div className="steps-line">{telegramAuth ? <><article><b>01</b><h3>Войдите через Telegram</h3><p>Подтвердите вход в Telegram — без почты и пароля.</p></article><article><b>02</b><h3>Выпустите ключ</h3><p>API-ключ создаётся в личном кабинете и показывается один раз.</p></article></> : <><article><b>01</b><h3>Сгенерируйте ключ</h3><p>Выполните <code>npm run key:generate</code> и добавьте ключ в <code>API_KEYS</code>.</p></article><article><b>02</b><h3>Подключите ключ</h3><p>Telegram-авторизация отключена; статический ключ уже готов к работе.</p></article></>}<article><b>03</b><h3>Отправьте GET</h3><p>Передайте ключ в Bearer-заголовке и получите JSON.</p></article></div></section>
    <section className="limits-section"><div><span className="eyebrow"><span /> Честное описание</span><h2>Что доступно сейчас</h2></div><div className="availability-list"><div><CheckCircle size={19} weight="fill" /><p><strong>Каталог и связи</strong><span>Фильмы, сериалы, эпизоды, персоны и внешние идентификаторы.</span></p></div><div><CheckCircle size={19} weight="fill" /><p><strong>Документация и ключи</strong><span>OpenAPI, интерактивные примеры и управление ключом в кабинете.</span></p></div><div className="muted"><Lightning size={19} /><p><strong>Покрытие дополняется</strong><span>Для части редких тайтлов могут отсутствовать изображения или тайминги.</span></p></div></div></section>
    <section className="final-cta"><span>Начните с одного запроса</span><h2>Данные уже собраны.<br />Соберите на них свой продукт.</h2><Link className="primary-action" href={user ? "/account" : telegramAuth ? "/auth/register" : "/auth/login"}>{user ? "Перейти в кабинет" : telegramAuth ? "Создать аккаунт" : "Настроить доступ"}<ArrowRight size={17} /></Link></section>
  </main><SiteFooter /><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(schema) }} /></div>;
}
