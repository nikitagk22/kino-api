import { Suspense } from "react";
import { AuthForm } from "@/components/AuthForm";
import { isTelegramAuthEnabled } from "@/lib/telegram-oidc";

export const dynamic = "force-dynamic";

export default function Page() {
  return <Suspense><AuthForm mode="register" telegramEnabled={isTelegramAuthEnabled()} /></Suspense>;
}
