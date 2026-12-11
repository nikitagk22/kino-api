"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Database, List, X } from "@phosphor-icons/react";

export function SiteHeader({ authenticated: initialAuth = false }: { authenticated?: boolean }) {
  const [open, setOpen] = useState(false);
  const [authenticated, setAuthenticated] = useState(initialAuth);

  useEffect(() => {
    if (!initialAuth) {
      fetch("/api/auth/me")
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          if (data?.data?.user) setAuthenticated(true);
        })
        .catch(() => {});
    }
  }, [initialAuth]);

  return (
    <header className="site-header">
      <div className="site-nav-wrap">
        <Link className="site-logo" href="/" aria-label="Kino API — главная"><span><Database size={17} weight="fill" /></span>Kino API</Link>
        <nav className={open ? "site-nav is-open" : "site-nav"} aria-label="Основная навигация">
          <Link href="/docs" onClick={() => setOpen(false)}>Документация</Link>
          <Link href="/#coverage" onClick={() => setOpen(false)}>Возможности</Link>
          <Link href="/#performance" onClick={() => setOpen(false)}>Скорость</Link>
          <Link href="/status" onClick={() => setOpen(false)}>Статус</Link>
          <div className="mobile-account-links">
            {authenticated ? <Link className="nav-cta" href="/account">Личный кабинет</Link> : <><Link href="/auth/login">Войти</Link><Link className="nav-cta" href="/auth/register">Получить API-ключ</Link></>}
          </div>
        </nav>
        <div className="desktop-account-links">
          {authenticated ? <Link className="nav-cta" href="/account">Личный кабинет</Link> : <><Link className="nav-login" href="/auth/login">Войти</Link><Link className="nav-cta" href="/auth/register">Получить API-ключ</Link></>}
        </div>
        <button className="site-menu-button" onClick={() => setOpen(!open)} aria-label={open ? "Закрыть меню" : "Открыть меню"}>{open ? <X size={20} /> : <List size={20} />}</button>
      </div>
    </header>
  );
}
