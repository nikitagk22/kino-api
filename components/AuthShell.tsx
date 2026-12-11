import Link from "next/link";
import { Database, LockKey, TelegramLogo } from "@phosphor-icons/react/dist/ssr";

export function AuthShell({ children }: { children: React.ReactNode }) {
  return <main className="auth-page"><section className="auth-aside"><Link className="site-logo" href="/"><span><Database size={17} weight="fill" /></span>Kino API</Link><div className="auth-aside-copy"><span>ДОСТУП К API</span><h2>Один аккаунт.<br />Один понятный ключ.</h2><p>Управляйте доступом к каталогу из личного кабинета.</p></div><div className="auth-benefits"><div><TelegramLogo size={20} weight="fill" /><span><strong>Вход через Telegram</strong><small>Без почты, паролей и регистрации вручную.</small></span></div><div><LockKey size={20} /><span><strong>Защищённые ключи</strong><small>Полный API-ключ показывается только один раз.</small></span></div></div></section><section className="auth-main">{children}</section></main>;
}
