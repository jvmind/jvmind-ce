import { defineConfig } from "vite";
import { resolve } from "path";

function injectCssLink() {
  let base = "/";
  return {
    name: "inject-css-link",
    configResolved(config) {
      base = config.base || "/";
    },
    transformIndexHtml(html) {
      if (html.includes("<!-- inject-css-link -->")) {
        // Respect the configured base so sub-path deploys (e.g. GitHub Pages
        // at /jvmind-ce/) resolve the stylesheet correctly.
        const prefix = base === "/" ? "" : base.replace(/\/$/, "");
        return html.replace(
          "<!-- inject-css-link -->",
          `<link rel="stylesheet" href="${prefix}/src/style.css">`
        );
      }
      return html;
    },
  };
}

export default defineConfig({
  root: ".",
  base: "/",
  plugins: [injectCssLink()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    assetsInlineLimit: 0,
    rollupOptions: {
      input: {
        main: resolve(__dirname, "index.html"),
        report: resolve(__dirname, "report.html"),
        mat: resolve(__dirname, "mat.html"),
      },
    },
  },
  server: {
    port: 3000,
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
});