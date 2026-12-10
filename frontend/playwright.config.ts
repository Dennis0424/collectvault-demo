import { existsSync } from "node:fs";
import { defineConfig } from "@playwright/test";

if (existsSync(".env.local")) process.loadEnvFile(".env.local");

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  timeout: 45_000,
  use: {
    baseURL: "http://127.0.0.1:3000",
    launchOptions: { ignoreDefaultArgs: ["--disable-back-forward-cache"] },
  },
  projects: [
    { name: "360px", use: { viewport: { width: 360, height: 800 } } },
    { name: "1440px", use: { viewport: { width: 1440, height: 900 } } },
  ],
});
