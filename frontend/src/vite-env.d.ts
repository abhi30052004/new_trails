/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE?: string;
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_MONITOR_API_BASE?: string;
  readonly VITE_MONITOR_SCREENSHOT_BASE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
