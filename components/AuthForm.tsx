"use client";

import { useSearchParams } from "next/navigation";
import { ArrowRight, TelegramLogo, WarningCircle } from "@phosphor-icons/react";

const ERROR_MESSAGES: Record<string, string> = {
  telegram_denied: "Вход через Telegram отменён. Попробуйте ещё раз.",
  telegram_state: "Сессия входа устарела. Начните вход заново.",
  telegram_expired: "Время ожидания входа истекло. Начните вход заново.",
  telegram_rate_limited: "Слишком много попыток входа. Попробуйте через несколько минут.",
  telegram_disabled: "Вход через Telegram отключён в этой установке. Используйте API-ключ из конфигурации.",
  telegram_unavailable: "Вход через Telegram временно не настроен. Попробуйте позже.",
  telegram_failed: "Не удалось подтвердить вход через Telegram. Попробуйте ещё раз.",
};

export function AuthForm({
  mode: _mode,
  telegramEnabled = true,
}: {
  mode: "login" | "register";
  telegramEnabled?: boolean;
}) {
  const searchParams = useSearchParams();
  const errorCode = searchParams.get("error");
  const error = errorCode ? (ERROR_MESSAGES[errorCode] ?? ERROR_MESSAGES.telegram_failed) : null;

  if (!telegramEnabled) {
    return <div className="auth-card">
      <div className="auth-heading">
        <span>TELEGRAM-АВТОРИЗАЦИЯ ОТКЛЮЧЕНА</span>
        <h1>Используйте API-ключ</h1>
        <p>В этой установке вход через Telegram выключен. Передавайте статический ключ из <code>API_KEYS</code> в заголовке <code>Authorization: Bearer …</code> или <code>X-API-Key</code>.</p>
      </div>
      <div className="telegram-start">
        <p>Ключ можно сгенерировать командой <code>npm run key:generate</code> и указать в <code>config/kino.yml</code> или <code>.env</code>.</p>
      </div>
    </div>;
  }

  return <div className="auth-card">
    <div className="auth-heading">
      <span>ВХОД БЕЗ ПАРОЛЯ</span>
      <h1>Войти через Telegram</h1>
      <p>Откроется Telegram. Подтвердите вход, и мы вернём вас в личный кабинет.</p>
    </div>
    <div className="telegram-start">
      <form className="telegram-login-form" action="/api/auth/telegram/start" method="get">
        <button className="auth-submit telegram-button" type="submit">
          <TelegramLogo size={19} weight="fill" />
          <span>Войти через Telegram</span>
          <ArrowRight size={17} />
        </button>
      </form>
      <p>При первом входе аккаунт создастся автоматически. Старые аккаунты и API-ключи сохранятся. Почта и пароль не нужны.</p>
    </div>
    {error && <div className="form-message error telegram-error"><WarningCircle size={17} />{error}</div>}
  </div>;
}
