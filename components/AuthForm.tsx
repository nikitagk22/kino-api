"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useState } from "react";
import { ArrowRight, CheckCircle, SpinnerGap, TelegramLogo, WarningCircle } from "@phosphor-icons/react";

interface LoginRequest {
  challenge: string;
  botUrl: string;
}

export function AuthForm({ mode: _mode }: { mode: "login" | "register" }) {
  const router = useRouter();
  const [request, setRequest] = useState<LoginRequest | null>(null);
  const [botReady, setBotReady] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!request || botReady) return;
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch(`/api/auth/telegram-status?challenge=${encodeURIComponent(request.challenge)}`);
        const data = await response.json();
        if (response.ok && data.data.ready) setBotReady(true);
        if (response.status === 410) {
          setError(data.error?.message ?? "Заявка истекла.");
          setRequest(null);
        }
      } catch {
        // A temporary polling failure should not interrupt manual code entry.
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [request, botReady]);

  async function startTelegram() {
    setLoading(true);
    setError(null);
    const popup = window.open("about:blank", "_blank");
    try {
      const response = await fetch("/api/auth/telegram-start", { method: "POST" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message ?? "Не удалось начать вход.");
      const nextRequest = { challenge: data.data.challenge, botUrl: data.data.botUrl };
      setRequest(nextRequest);
      setBotReady(false);
      if (popup) popup.location.href = nextRequest.botUrl;
      else window.location.href = nextRequest.botUrl;
    } catch (cause) {
      popup?.close();
      setError(cause instanceof Error ? cause.message : "Не удалось начать вход.");
    } finally {
      setLoading(false);
    }
  }

  async function verifyCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!request) return;
    setLoading(true);
    setError(null);
    const values = new FormData(event.currentTarget);
    try {
      const response = await fetch("/api/auth/telegram-verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ challenge: request.challenge, code: values.get("code") }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message ?? "Не удалось подтвердить код.");
      router.replace("/account");
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Не удалось подтвердить код.");
    } finally {
      setLoading(false);
    }
  }

  return <div className="auth-card">
    <div className="auth-heading">
      <span>ВХОД БЕЗ ПАРОЛЯ</span>
      <h1>Войти через Telegram</h1>
      <p>Бот подтвердит ваш Telegram-аккаунт и выдаст одноразовый код.</p>
    </div>
    {!request ? <div className="telegram-start">
      <button className="auth-submit telegram-button" type="button" onClick={startTelegram} disabled={loading}>
        {loading ? <SpinnerGap className="spin" size={18} /> : <TelegramLogo size={19} weight="fill" />}
        <span>Продолжить в Telegram</span>
        {!loading && <ArrowRight size={17} />}
      </button>
      <p>При первом входе аккаунт создастся автоматически. Почта и пароль не нужны.</p>
    </div> : <form className="auth-form telegram-code-form" onSubmit={verifyCode}>
      <div className={`telegram-status ${botReady ? "ready" : ""}`}>
        {botReady ? <CheckCircle size={19} weight="fill" /> : <SpinnerGap className="spin" size={19} />}
        <span>{botReady ? "Код создан. Введите его ниже." : "Ожидаем нажатия «Старт» в боте…"}</span>
      </div>
      <label>
        <span>Код из сообщения бота</span>
        <input className="telegram-code-input" name="code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} placeholder="000000" autoFocus required />
        <small>Код действует 10 минут, доступно 5 попыток</small>
      </label>
      <a className="telegram-reopen" href={request.botUrl} target="_blank" rel="noreferrer"><TelegramLogo size={16} weight="fill" /> Открыть бота ещё раз</a>
      {error && <div className="form-message error"><WarningCircle size={17} />{error}</div>}
      <button className="auth-submit" disabled={loading}>
        {loading && <SpinnerGap className="spin" size={18} />}<span>Подтвердить код</span>{!loading && <ArrowRight size={17} />}
      </button>
      <button className="telegram-restart" type="button" onClick={() => { setRequest(null); setBotReady(false); setError(null); }}>Начать заново</button>
    </form>}
    {!request && error && <div className="form-message error telegram-error"><WarningCircle size={17} />{error}</div>}
  </div>;
}
