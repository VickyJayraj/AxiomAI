"use client";

import { useEffect, useState } from "react";

type AppConfig = {
  clerk_publishable_key: string;
  upload_mib: number;
  demo_auth: boolean;
};

export function useAppConfig() {
  const [config, setConfig] = useState<AppConfig | null>();

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch("/app-config", { signal: controller.signal });
        if (!response.ok) throw new Error("Application settings unavailable");
        const data: AppConfig = await response.json();
        if (!controller.signal.aborted) {
          setConfig({
            ...data,
            clerk_publishable_key: data.clerk_publishable_key || process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY || "",
          });
        }
      } catch {
        if (!controller.signal.aborted) setConfig(null);
      }
    }
    void load();
    return () => controller.abort();
  }, []);

  return config;
}
