import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { getCurrentUser, isAdminUser } from "@/lib/auth";
import { SiteHeader } from "@/components/SiteHeader";
import { IpAdminPanel } from "@/components/IpAdminPanel";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "IP-лимиты — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  const user = await getCurrentUser();
  if (!user) redirect("/auth/login");
  if (!isAdminUser(user)) redirect("/account");

  return (
    <div className="account-page">
      <SiteHeader authenticated />
      <main className="ip-admin-page">
        <header className="ip-admin-header">
          <div>
            <span>АДМИН-ПАНЕЛЬ</span>
            <h1>IP-лимиты и блокировки</h1>
            <p>
              Лимит применяется к IP-адресу, а не к API-ключу. Здесь можно посмотреть
              нагрузку, найти шумные адреса и временно заблокировать их.
            </p>
          </div>
          <Link className="account-secondary" href="/account">Назад в кабинет</Link>
        </header>
        <IpAdminPanel />
      </main>
    </div>
  );
}
