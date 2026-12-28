/** @type {import('next').NextConfig} */
const rawBasePath = (process.env.NEXT_PUBLIC_BASE_PATH || "").trim();
// GitHub Pages serves this repository under /twiggy-genie-platform/.
// Default builds (local FastAPI / Docker / Render) stay at the site root.
const basePath = rawBasePath
  ? `/${rawBasePath.replace(/^\/+|\/+$/g, "")}`
  : "";

const nextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
  poweredByHeader: false,
  reactStrictMode: true,
  ...(basePath ? { basePath } : {}),
};

export default nextConfig;
