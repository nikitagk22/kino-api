"use client";

import { useState } from "react";
import { Check, Clipboard, Play } from "@phosphor-icons/react";
import { copyText } from "@/lib/copy-text";

const samples = {
  search: { label: "Поиск", path: "/api/v1/titles/search?q=Дюна", response: { data: [{ id: { tmdb: 438631, kinopoisk: 409118 }, type: "movie", title: { ru: "Дюна", en: "Dune" }, release: { year: 2021, runtimeMinutes: 155 }, ratings: { kinopoisk: { value: 7.7 }, imdb: { value: 8.0 } } }] } },
  title: { label: "Тайтл", path: "/api/v1/titles/by/tmdb/438631?type=movie", response: { data: { id: { tmdb: 438631, imdb: "tt1160419" }, title: { ru: "Дюна", original: "Dune" }, genres: ["Фантастика", "Приключения"], countries: ["США", "Канада"] } } },
  episode: { label: "Эпизоды", path: "/api/v1/tv/by/tmdb/1399/seasons/1/episodes", response: { data: [{ episode_number: 1, name_ru: "Зима близко", runtime: 62 }, { episode_number: 2, name_ru: "Королевский тракт", runtime: 56 }] } },
};

export function HomeDemo() {
  const [active, setActive] = useState<keyof typeof samples>("search");
  const [copied, setCopied] = useState(false);
  const sample = samples[active];
  const command = `curl \"https://api.example.com${sample.path}\" -H \"Authorization: Bearer kino_live_••••••\"`;
  return <div className="home-demo">
    <div className="demo-window-bar"><div><i /><i /><i /></div><span>api-request.sh</span><span className="demo-live"><i /> LIVE</span></div>
    <div className="demo-tabs">{Object.entries(samples).map(([key, value]) => <button key={key} className={active === key ? "active" : ""} onClick={() => setActive(key as keyof typeof samples)}>{value.label}</button>)}</div>
    <div className="demo-request"><span>GET</span><code>{sample.path}</code><Play size={15} weight="fill" /></div>
    <div className="demo-code-wrap"><button aria-label="Скопировать запрос" onClick={async () => { if (await copyText(command)) { setCopied(true); setTimeout(() => setCopied(false), 1200); } }}>{copied ? <Check size={16} /> : <Clipboard size={16} />}</button><pre>{JSON.stringify(sample.response, null, 2)}</pre></div>
  </div>;
}
