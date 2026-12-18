import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";

// Builds everything (JS + CSS) into one dist/index.html so the dashboard
// opens offline from an email attachment. The backend uses that file as a
// template and fills in the __KOC_DATA__ placeholder each month.
export default defineConfig({
  plugins: [viteSingleFile()],
  build: { target: "es2022", outDir: "dist", emptyOutDir: true },
});
