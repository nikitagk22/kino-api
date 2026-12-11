"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ArrowClockwise,
  MagnifyingGlass,
  Prohibit,
  ShieldCheck,
  WarningCircle,
} from "@phosphor-icons/react";

interface IpStat {
  ip: string;
  requests: number;
  total_requests: string;
  blocked_requests: string;
  blocked_until: string | null;
  banned_until: string | null;
  ban_reason: string | null;
  banned_at: string | null;
  banned_by: string | null;
  first_seen_at: string;
  last_seen_at: string;
  last_endpoint: string | null;
  last_user_agent: string | null;
  last_key_prefix: string | null;
  last_limit: number | null;
  over_limit_requests: number;
  over_limit_window_started_at: string;
  is_banned: boolean;
}

interface Summary {
  tracked_ips: number;
  active_ips: number;
  banned_ips: number;
  total_requests: string;
  blocked_requests: string;
}

type Sort = "requests" | "total" | "blocked" | "recent";

const EMPTY_SUMMARY: Summary = {
  tracked_ips: 0,
  active_ips: 0,
  banned_ips: 0,
  total_requests: "0",
  blocked_requests: "0",
};

function number(value: string | number | null | undefined) {
  return Number(value ?? 0).toLocaleString("ru-RU");
}

function dateTime(value: string | null | undefined) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "medium" });
}

export function IpAdminPanel() {
  const [items, setItems] = useState<IpStat[]>([]);
  const [summary, setSummary] = useState<Summary>(EMPTY_SUMMARY);
  const [rateLimit, setRateLimit] = useState(8);
  const [burst, setBurst] = useState(2);
  const [autoBanAfter, setAutoBanAfter] = useState(200);
  const [autoBanWindowMinutes, setAutoBanWindowMinutes] = useState(10);
  const [autoBanMinutes, setAutoBanMinutes] = useState(30);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<Sort>("requests");
  const [bannedOnly, setBannedOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [banTarget, setBanTarget] = useState("");
  const [banMinutes, setBanMinutes] = useState(60);
  const [banReason, setBanReason] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const params = new URLSearchParams({
        q,
        sort,
        limit: "100",
        ...(bannedOnly ? { banned: "1" } : {}),
      });
      const response = await fetch(`/api/admin/ips?${params}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message ?? "Не удалось загрузить статистику");
      setItems(data.data.items);
      setSummary(data.data.summary);
      setRateLimit(data.data.rateLimit);
      setBurst(data.data.burst);
      setAutoBanAfter(data.data.autoBanAfter);
      setAutoBanWindowMinutes(data.data.autoBanWindowMinutes);
      setAutoBanMinutes(data.data.autoBanMinutes);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Не удалось загрузить статистику");
    } finally {
      setLoading(false);
    }
  }, [q, sort, bannedOnly]);

  useEffect(() => {
    const initial = setTimeout(() => void load(), 0);
    const timer = setInterval(() => void load(), 15_000);
    return () => {
      clearTimeout(initial);
      clearInterval(timer);
    };
  }, [load]);

  async function action(body: Record<string, unknown>) {
    setSaving(true);
    setError(null);
    try {
      const response = await fetch("/api/admin/ips", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message ?? "Не удалось выполнить действие");
      await load();
      return true;
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Не удалось выполнить действие");
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function handleBan(event: React.FormEvent) {
    event.preventDefault();
    if (!banTarget.trim()) return;
    const ok = await action({
      action: "ban",
      ip: banTarget.trim(),
      minutes: banMinutes,
      reason: banReason.trim() || null,
    });
    if (ok) {
      setBanTarget("");
      setBanReason("");
    }
  }

  async function handleUnban(ip: string) {
    if (!window.confirm(`Снять блокировку с ${ip}?`)) return;
    await action({ action: "unban", ip });
  }

  return (
    <div className="ip-admin">
      <div className="ip-admin-summary">
        <div>
          <strong>{number(summary.tracked_ips)}</strong>
          <span>IP в статистике</span>
        </div>
        <div>
          <strong>{number(summary.active_ips)}</strong>
          <span>Активны за 5 минут</span>
        </div>
        <div>
          <strong>{number(summary.banned_ips)}</strong>
          <span>Забанены</span>
        </div>
        <div>
          <strong>{number(summary.total_requests)}</strong>
          <span>Всего запросов</span>
        </div>
        <div>
          <strong>{number(summary.blocked_requests)}</strong>
          <span>Отклонено лимитом</span>
        </div>
        <div>
          <strong>{rateLimit} + {burst} req/s</strong>
          <span>Лимит / burst на IP</span>
        </div>
        <div>
          <strong>{autoBanAfter} / {autoBanWindowMinutes} мин</strong>
          <span>Автобан после превышений</span>
        </div>
      </div>

      <form className="ip-admin-ban" onSubmit={handleBan}>
        <div className="ip-admin-ban-title">
          <Prohibit size={18} />
          <div>
            <strong>Временный бан IP</strong>
            <span>
              Бан применяется на всех репликах API и снимается автоматически.
              Автобан: {autoBanAfter} превышений за {autoBanWindowMinutes} минут →
              бан на {autoBanMinutes} минут.
            </span>
          </div>
        </div>
        <div className="ip-admin-ban-fields">
          <label>
            <span>IP-адрес</span>
            <input
              type="text"
              value={banTarget}
              onChange={(event) => setBanTarget(event.target.value)}
              placeholder="203.0.113.10"
              required
            />
          </label>
          <label>
            <span>Срок</span>
            <select
              value={banMinutes}
              onChange={(event) => setBanMinutes(Number(event.target.value))}
            >
              <option value={15}>15 минут</option>
              <option value={60}>1 час</option>
              <option value={360}>6 часов</option>
              <option value={1440}>24 часа</option>
              <option value={10080}>7 дней</option>
              <option value={43200}>30 дней</option>
            </select>
          </label>
          <label className="ip-admin-reason">
            <span>Причина</span>
            <input
              type="text"
              value={banReason}
              onChange={(event) => setBanReason(event.target.value)}
              placeholder="Например: парсер, превышение лимита"
              maxLength={300}
            />
          </label>
          <button type="submit" className="account-primary" disabled={saving || !banTarget.trim()}>
            {saving ? "Сохраняю…" : "Забанить"}
          </button>
        </div>
      </form>

      <div className="ip-admin-toolbar">
        <label className="ip-admin-search">
          <MagnifyingGlass size={16} />
          <input
            type="search"
            value={q}
            onChange={(event) => setQ(event.target.value)}
            placeholder="Поиск по IP"
          />
        </label>
        <select value={sort} onChange={(event) => setSort(event.target.value as Sort)}>
          <option value="requests">По текущей нагрузке</option>
          <option value="total">По всего запросам</option>
          <option value="blocked">По отклонённым</option>
          <option value="recent">По последней активности</option>
        </select>
        <label className="ip-admin-check">
          <input
            type="checkbox"
            checked={bannedOnly}
            onChange={(event) => setBannedOnly(event.target.checked)}
          />
          Только забаненные
        </label>
        <button type="button" className="account-secondary" onClick={() => void load()}>
          <ArrowClockwise size={16} />
          Обновить
        </button>
      </div>

      {error && (
        <div className="ip-admin-error">
          <WarningCircle size={16} />
          {error}
        </div>
      )}

      {loading ? (
        <div className="account-empty">
          <span>Загружаю статистику…</span>
        </div>
      ) : items.length === 0 ? (
        <div className="account-empty">
          <ShieldCheck size={25} />
          <strong>Пока нет данных</strong>
          <span>Статистика появится после первых запросов к API.</span>
        </div>
      ) : (
        <div className="ip-admin-table-wrap">
          <div className="ip-admin-table">
            <div className="ip-admin-row ip-admin-head">
              <span>IP / ключ</span>
              <span>Сейчас</span>
              <span>Всего</span>
              <span>Отклонено</span>
              <span>Последняя активность</span>
              <span>Статус</span>
              <span />
            </div>
            {items.map((item) => (
              <div className={`ip-admin-row ${item.is_banned ? "is-banned" : ""}`} key={item.ip}>
                <div>
                  <strong>{item.ip}</strong>
                  <span>{item.last_key_prefix ?? "anonymous"}</span>
                </div>
                <span>{number(item.requests)} / {item.last_limit ?? rateLimit}</span>
                <span>{number(item.total_requests)}</span>
                <span>{number(item.blocked_requests)}</span>
                <div>
                  <strong>{dateTime(item.last_seen_at)}</strong>
                  <span>{item.last_endpoint ?? "—"}</span>
                </div>
                <div>
                  {item.is_banned ? (
                    <>
                      <strong className="ip-status-banned">Забанен</strong>
                      <span>до {dateTime(item.banned_until)}</span>
                      {item.ban_reason && <span>{item.ban_reason}</span>}
                    </>
                  ) : (
                    <>
                      <strong className="ip-status-ok">Активен</strong>
                      <span>{item.last_user_agent?.slice(0, 80) ?? "—"}</span>
                      {item.over_limit_requests > 0 && (
                        <span>превышений: {number(item.over_limit_requests)} / {autoBanAfter}</span>
                      )}
                    </>
                  )}
                </div>
                <div className="ip-admin-actions">
                  {item.is_banned ? (
                    <button
                      type="button"
                      className="account-secondary"
                      onClick={() => void handleUnban(item.ip)}
                      disabled={saving}
                    >
                      Разбанить
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="ip-admin-ban-btn"
                      onClick={() => {
                        setBanTarget(item.ip);
                        window.scrollTo({ top: 0, behavior: "smooth" });
                      }}
                    >
                      <Prohibit size={14} />
                      Бан
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
