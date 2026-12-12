import { SiteHeader } from "@/components/SiteHeader";
import { SiteFooter } from "@/components/SiteFooter";
export function LegalPage({ title, updated, children }: { title: string; updated: string; children: React.ReactNode }) { return <div className="marketing-page"><SiteHeader /><main className="legal-page"><header><span>ПРАВОВАЯ ИНФОРМАЦИЯ</span><h1>{title}</h1><p>Обновлено: {updated}</p></header><article>{children}</article></main><SiteFooter /></div>; }
