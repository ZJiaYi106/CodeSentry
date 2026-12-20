import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const root = loadEnv(mode, "..", ["BACKEND_PORT", "VITE_API_BASE_URL"]);
  const local = loadEnv(mode, ".", "VITE_API_BASE_URL");
  const api = local.VITE_API_BASE_URL || root.VITE_API_BASE_URL
    || `http://localhost:${root.BACKEND_PORT || "8000"}`;

  return {
    plugins: [react()],
    define: { "import.meta.env.VITE_API_BASE_URL": JSON.stringify(api) },
    server: {
      host: "127.0.0.1",
      port: 5173,
    },
  };
});
